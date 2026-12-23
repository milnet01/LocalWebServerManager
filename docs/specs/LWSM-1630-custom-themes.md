<!-- ants-spec-format: 1 -->
# LWSM-1630 — Make your own colour theme and import it

**Status:** accepted (2026-12-22).
**Kind:** feature.
**Source:** ROADMAP LWSM-1630 (user-request-2026-12-22).
**Pairs with:** LWSM-1558 — this item adds a key to the profile that spec defines (§ 11).

Layman: you can write your own colours in a small file, load it into the app,
and pick it from the Theme menu like the built-in ones.

## 1. Goal

After this ships, *Settings > Theme* can save the theme on screen to a file,
import a theme file someone edited or was sent, and remove an imported one.
An imported theme is listed after the built-in ones and is remembered. A theme
that is hard to read is imported only after a warning that names each pair of
colours, and one key press always brings a readable theme back. An exported
profile carries the imported theme in use. A page in the repository explains
every colour.

## 2. Problem

1. **The themes are fixed.** `theme.THEMES` is a literal in `theme.py`, and the
   Theme menu (`MainWindow._build_theme_menu`) lists exactly its entries. A user
   whose eyes need other colours cannot have them without changing the code.
2. **Nothing in the app can judge a theme.** The contrast arithmetic is in
   `tests/contrast.py` and the list of pairs is in `tests/test_theme.py`, so
   neither ships.
3. **A profile holds only a theme's id** (`settings.PORTABLE_KEYS`). An id naming a
   theme the new computer does not have falls back to the default.

## 3. Scope decisions (agreed with the user)

**The user's own** (2026-12-22): people can create themes and import them, with
checks in place and a guide on how to do it.

**Recommendations the user deferred to** (2026-12-22). They are not the user's
words:

- A hard-to-read theme is imported with a warning and never refused.
- An imported theme cannot claim high contrast. That is a promise of 7:1 the
  build proves for the built-in palettes, and nothing proves it here.
- A theme's name is its identity. Importing the same name again replaces the
  theme, after a question.
- The app keeps its own cleaned copy of an imported theme, so deleting or
  moving the original file changes nothing.
- An import switches to the new theme at once: people import a theme to use it.
- **Ctrl+Shift+T** returns to Midnight, the default, from anywhere in the app.
- The way to start is *Save this theme as a file*, not a separate starter file.
- A profile carries the imported theme in use, and no other.
- At most 20 imported themes, so the menu stays usable at 200 % text.
- The guide opens in the browser from the Theme menu.

## 4. Design

### 4.1 The file

UTF-8 JSON, at most `configfile.MAX_FILE_BYTES`:

```json
{
  "schema_version": 1,
  "name": "Harbour",
  "is_dark": true,
  "colours": {
    "window": "#131a2b",
    "base": "#0d1320",
    "alt_base": "#1b2336",
    "text": "#e6e9f0",
    "muted_text": "#8b93a7",
    "accent": "#d4af37",
    "accent_soft": "#6b5d2e",
    "attention": "#e0654f",
    "border": "#566ba4",
    "state_running": "#1c9f31",
    "state_starting": "#2993c1",
    "state_wrong_port": "#b87f0f",
    "state_foreign": "#a278cc",
    "state_blocked": "#e46219",
    "state_failed": "#e26058",
    "state_stopped": "#848a92",
    "state_unknown": "#d2ae2d"
  }
}
```

All four top-level keys are required.

- **`schema_version`** is the integer 1. A higher one is refused: *"was made for a
  newer version of this app"*. It rises only for a change that an older app
  would misread; adding a colour is not one (§ 4.3).
- **`name`** is a string. It is cleaned by `configfile.clean_display_text`, its
  runs of white space become one space, its ends are trimmed, and it is put in
  Unicode NFC. The result must hold a letter or digit and at most
  `MAX_THEME_NAME_CHARS = 40` characters. A longer one is refused, not cut: two
  cut names could become one.
- **`is_dark`** is `true` or `false`. It places the theme in the menu (§ 4.7).
- **`colours`** is an object holding the tokens of § 4.2. A value is a string
  matching `\A#[0-9a-fA-F]{6}\Z`, stored in lower case. No other form is read:
  no short form, colour name or transparency.

Any other key, at the top or in `colours`, is ignored and named in a note. That
includes `high_contrast`. A key given twice refuses the file, because either value
could be the one meant.

### 4.2 The colours

`themefile.TOKENS` lists every colour field of `theme.Theme`, in its order. The words
are what a warning calls it.

| Token | Words in a warning | What it paints today |
|---|---|---|
| `window` | the window background | the window, buttons, dialogs |
| `base` | the background of menus, lists and text boxes | those, tooltips, and the text of a selection or a pressed button |
| `alt_base` | the striped-row background | nothing yet |
| `text` | ordinary text | text and button labels |
| `muted_text` | quiet text | placeholders and "nothing here" labels |
| `accent` | the highlight colour | the focus outline, selections, links, a pressed button |
| `accent_soft` | the soft highlight colour | nothing yet |
| `attention` | attention text | nothing yet |
| `border` | the outline colour | outlines of rows and controls |
| `state_*` | the state's own word, from `projectrow.state_word` | that state's word and symbol on a row |

### 4.3 A colour a later version adds

`themefile.FALLBACKS` maps each token added after this item to one of the tokens of
§ 4.1's example. It ships empty. When a file lacks a token that has a fallback,
the token takes that colour and a note says so. When it lacks one without a
fallback, the file is refused, naming every missing token. So a file made for
this version keeps working in every later one, and a later file is read here with
its extra colours ignored.

### 4.4 Reading, writing and keeping themes

A new core module, `src/lwsm/themefile.py`, with no Qt but `QtCore`:

```python
SCHEMA_VERSION = 1
MAX_THEME_NAME_CHARS = 40
MAX_STORED_THEMES = 20
TOKENS: tuple[str, ...]  # § 4.2, in order
FALLBACKS: Mapping[str, str] = {}


@dataclass(frozen=True)
class ThemeFile:
    name: str
    is_dark: bool
    colours: Mapping[str, str]  # exactly TOKENS, each "#rrggbb" in lower case

    @property
    def theme_id(self) -> str: ...

    @property
    def file_name(self) -> str: ...  # <theme_id>.json, its name in the folder


class ThemeRefused(ConfigFileError):
    reasons: tuple[str, ...]  # never empty


def parse_theme(document: object) -> tuple[ThemeFile, tuple[str, ...]]:
    """The theme and its notes, or ThemeRefused with every reason found."""


def read_theme(path: Path) -> tuple[ThemeFile, tuple[str, ...]]:
    """parse_theme on configfile.load_json_object, refusing a repeated key.
    Every failure, a missing file included, is ThemeRefused."""


def theme_payload(theme: ThemeFile) -> dict[str, object]:
    """§ 4.1's object, in its order."""


def write_theme(path: Path, theme: ThemeFile, *, sweep_stale: bool = True) -> None:
    """theme_payload, indented, through configfile.write_atomically."""


@dataclass(frozen=True)
class RefusedFile:
    file_name: str
    reason: str


def default_themes_path() -> Path:
    """The folder below. Raises RegistryError when there is no home folder."""


@dataclass(frozen=True)
class Replaced:
    shown: str  # the theme's name, or the file's when it holds no usable theme
    is_theme: bool


class ThemeStore:
    themes: dict[str, ThemeFile]  # by theme_id
    refused: tuple[RefusedFile, ...]
    not_read: tuple[RefusedFile, ...]  # files past MAX_STORED_THEMES
    unread: str | None  # why the folder could not be read, told at the start

    def __init__(self, directory: Path) -> None: ...  # reads; never raises
    def save(self, theme: ThemeFile) -> None: ...
    def replaced_by(self, theme: ThemeFile) -> Replaced | None: ...
    def may_be_only_copy(self, file_name: str) -> bool: ...
    def remove(self, file_name: str) -> None: ...
```

**Identity.** `theme_id` is `user-` and the first 16 hexadecimal digits of the
SHA-256 of the casefolded name in UTF-8. It fits `settings.THEME_ID_CHARSET` and
`MAX_THEME_ID_CHARS`, works for a name in any script, and is the same on every
computer. No built-in id starts with `user-`.

**The folder** is `themes` beside `projects.json`
(`registry.default_projects_path().with_name("themes")`), and a theme is
`<theme_id>.json` in it. `write_atomically` creates the folder on the first save.
The app's copy holds what § 4.1 defines and nothing it ignored.

**Reading the folder** happens once, at start. The `*.json` names are sorted and
the first `MAX_STORED_THEMES` are read with `read_theme`; the rest are only named. A
file whose name is not the one its theme's name gives is refused: *"Its name was
changed by hand, or it was copied here; use Import a theme."*. A missing folder is
an empty store.

Saving and removing change the folder first, then memory. A
`ConfigFileNotDurable` means the file was written, so `save` records the theme before
passing it on.
**Saving** a theme that is not in the folder yet is refused, as a
`ConfigFileError`, when the folder already holds `MAX_STORED_THEMES` `*.json` files:
*"The app keeps at most 20 theme files, and there are 20. Remove one first, under
Settings > Theme > Remove a theme."*, with how many to remove when it is more than one.
**`replaced_by`** says what a save would lose, from the folder and from memory: the
theme already there when its values, its name's spelling or a key the app ignores differ,
or a file that holds no theme of this id. A theme is named as the menu shows it.
**Removing** deletes a theme the app wrote and still uses. Any other file may be the
user's only copy (`may_be_only_copy`: refused, unread, or changed since it was read), so it
goes to the desktop's bin through `QFile.moveToTrash`; when the bin refuses it, it stays
and `remove` raises `ConfigFileError`. A file already gone counts as removed. A symlink is
itself removed, never what it points to.

**Special files.** `configfile.read_bounded` refuses anything but a regular file and
never waits on a pipe. It follows a symlink to a regular file, as it does for every
config file: only checked colours and a cleaned name come out of what it reads.
Writing refuses to replace a symlink (`refuse_existing_target`).

### 4.5 The refusal reasons

Each is one plain sentence naming the key or colour at fault. A value is quoted,
through `configfile.quoted`, only when it is a string: `repr` of a deeply nested value
can itself fail. `BoundedReasons` holds the list to 20.

| Problem | Reason |
|---|---|
| cannot be opened, not a regular file, or too large | "The file cannot be read: …" with the system's reason |
| not UTF-8 | "The file is not saved as UTF-8 text." |
| not JSON | "The file has a typing mistake near line N, or the line above it, often a missing or extra comma or quote mark." On line 1 without "or the line above it" |
| `NaN`, a huge number, nesting too deep | "The file holds something no theme file needs." |
| not an object, or none of the keys `name`, `is_dark`, `colours` and `colors` | "This is not a theme file." |
| `colors` and no `colours` | "“colors” must be spelled “colours” here.", and the mistakes inside it |
| `colours` is not an object | "“colours” must hold the colours, between { and }." |
| a repeated key | "“accent” is given twice." |
| a missing colour | "The colour “accent” is missing." |
| a bad colour | "The colour “accent” is '#12'; write it as # and six digits or letters a to f, in quote marks, such as "#1b2a44"." |

The other keys follow the same pattern.

### 4.6 One home for the contrast arithmetic

`tests/contrast.py` moves whole to `src/lwsm/contrast.py`, a core module with no Qt.
`tests/test_theme.py` and `scripts/derive_state_tokens.py` import it from there, and the
old file is deleted. The lists `TEXT_TOKENS` and `SURFACES` move there from
`tests/test_theme.py` too. It gains:

```python
@dataclass(frozen=True)
class Shortfall:
    kind: Literal["text", "selected", "focus", "outline", "alike"]
    first: str  # a token
    second: str  # a token
    measured: float
    needed: float


def shortfalls(
    colours: Mapping[str, str], text_floor: float = TEXT_FLOOR
) -> tuple[Shortfall, ...]:
    """Every pair below its floor, in the order of the table below."""
```

| Kind | Pairs | Floor |
|---|---|---|
| `text` | each of `TEXT_TOKENS` on each of `SURFACES` | `text_floor` |
| `selected` | `base` on `accent` | `text_floor` |
| `focus` | `accent` on each of `SURFACES` | `INDICATOR_FLOOR` |
| `outline` | `border` on each of `SURFACES` | `INDICATOR_FLOOR` |
| `alike` | every two `state_*` tokens | `STATE_SEPARATION`, by `delta_e2000` |
| `alike` | a `state_*` token equal to `text` | measured 0, needed `STATE_SEPARATION` |

These are the colour pairs `tests/test_theme.py` holds the built-in themes to. Its
other checks, the accent's hue and what is drawn on real controls, stay tests of
the built-in themes: they are not about a pair a user could be told of.

### 4.7 The Theme menu

After the built-in groups, which do not change:

1. a separator and the imported themes, light before dark and by name within
   each, when there are any;
2. a separator, then **&Import a theme...**, **&Save this theme as a file...**, the
   submenu **&Remove a theme**, and **&How to make a theme**;
3. a separator, then **&Back to Midnight**, with the shortcut Ctrl+Shift+T.

An imported theme's entry joins the same exclusive group and shows its name with
every `&` doubled, so a name never makes a keyboard letter
(LWSM-1623's rule). It has no letter of its own, like the built-in names; arrow
keys reach it. The entries of points 2 and 3 have distinct letters, none of them the
F of **&Follow system**. Their text is set in `_retranslate_menus`. *Midnight* in
the last entry is the default theme's own label.

`MainWindow` takes `theme_store: ThemeStore | None = None`. With none, as when there is
no home folder, *Import* and *Remove* are not offered. *Remove a theme* is disabled
while there is nothing to remove.

`theme.py` gains `imported_theme(file: ThemeFile) -> Theme`, which sets
`high_contrast=False`, and `Theme.colours() -> dict[str, str]`. `theme_for_id` and
`mainwindow._known_theme_id` take the imported themes as a mapping beside `THEMES`.
`THEMES` itself is never added to, so the tests and scripts that read it keep meaning
the built-in themes. **Follow system** never picks an imported theme.

### 4.8 Import

`MainWindow._import_theme`, in this order:

1. Choose a file (`choose_theme_to_open`, an injected seam like
   `choose_profile_to_open`).
2. `read_theme`. A name equal, casefolded and without the characters nobody
   sees (Unicode category Cf and the others it says to draw as nothing), to a built-in
   theme's label
   (`theme.is_builtin_name(name) -> bool`) is one more reason to refuse:
   *"“Midnight” is the name of a theme that comes with the app. Give yours another
   name."* On a refusal, show § 4.9's dialog listing the reasons, with only
   **Close**, and stop. Nothing has changed.
3. Compute `shortfalls(theme.colours)` and `ThemeStore.replaced_by(theme)`.
4. If either is so, ask with § 4.9's dialog. Anything but **Import** stops here with
   nothing changed.
5. `ThemeStore.save`. If it fails, a dialog (§ 4.9) says the theme was not imported
   and why, and nothing else changes. `ConfigFileNotDurable` means it was written: go on,
   and say it may not survive a crash.
6. Rebuild the imported entries and call `set_theme` with the new id, which applies
   it and saves the choice.
7. The banner says the theme is in use, that Ctrl+Shift+T goes back to Midnight, and
   what was ignored or filled in.

### 4.9 The dialog, and being able to read it

`QuestionDialog`, in a new UI module `src/lwsm/themedialog.py`, is modal: a heading, a
read-only `QPlainTextEdit` that Tab leaves and the arrow keys scroll, and the buttons.
All text is plain text. **Cancel** is the default button and Escape. The import
question holds, in this order, each only when it applies:

- that it replaces the theme of that name, as the menu shows it, or the file in the
  themes folder that cannot be used and may be the only copy;
- that some colours are hard to read together, then **every** shortfall on a line of
  its own, such as *"Quiet text on the window background: 2.31 to 1, needs 4.5 to 1"*,
  *"The focus outline on the striped-row background: …"* or *"The word “running” and
  the word “starting” look too alike"*. A ratio is rounded down, so a near miss never reads
  as a pass;
- after a shortfall, that Ctrl+Shift+T brings Midnight back if the window cannot be
  read.

**The question is always drawn in a built-in theme.** While an imported theme is
active, `_import_theme`, `_remove_theme` and `_save_theme_file` run from the first question,
the file chooser included, to the last answer inside `_in_readable_theme()`, a context
manager. It paints the whole app in Midnight and on leaving, by any route, paints the theme
`self._theme_id` names. The painting is the first half of `set_theme`, moved to
`_paint_theme(theme)`: the application palette, the window's style sheet and every row. With
a built-in theme active it paints nothing. A theme chosen while it is entered, by a profile
import that finishes or by the desktop, is painted on leaving, never under the question.

**A failure of one of these actions is shown in the same dialog**, painted the same way,
with only **Close**: a theme not kept, not removed or not written, a guide no browser opened,
and an unexpected error. The banner is drawn in the active theme, which may be unreadable, so
it carries only successes, and an error when the dialog itself is what failed.

It paints the app because a dialog cannot be themed alone here. Measured 2026-12-22
on the pinned PySide6, offscreen: under a parent that carries a style sheet, a palette
set on the dialog, or on it and every child, did not reach its text box, and its label
and field stayed in the unreadable colours.

### 4.10 The way back

**&Back to Midnight** calls `set_theme(DEFAULT_THEME)`, which also saves it. Its shortcut
works from the main window and from the app's non-modal windows, with no menu open and
nothing readable. A modal dialog blocks it; Escape closes every modal dialog first. The
imported theme stays in the menu. The port lookup and the Update window can be open while the
main window is hidden in the tray, where Qt ignores a shortcut whose widgets are all hidden, so
each carries the same action. The main window stays in the tray.

At start, `build_window` makes the `ThemeStore` before the window. When the stored id
names no built-in or imported theme, the app opens in Midnight and a startup notice says
that the chosen theme could not be used, that Midnight is shown, and to choose another under
Settings > Theme or, for an imported theme, import it again. `settings.json` is not
rewritten, so a theme file that comes back is used at the next start. Each refused file
and the count of unread ones also get a notice, except the chosen theme's own file: its
reason is in the first notice, so one broken file is one message. The notice about unread files
gives both numbers and says to remove some.

### 4.11 Remove

*Remove a theme* lists every stored theme by name, then every refused file and the first
`MAX_STORED_THEMES` unread ones by file name, so they can be cleared without a file manager. Choosing one asks with
§ 4.9's dialog, buttons **Remove** and **Cancel**. The question says that the app's own copy is
deleted, or that the file may be the only copy and goes to the desktop's bin (§ 4.4). Yes calls
`ThemeStore.remove`. If that fails, § 4.9's dialog says why and nothing changes. If the removed
theme was active, or the settings still name the removed file because it could not be used at
start, `set_theme(DEFAULT_THEME)` follows.

### 4.12 Save this theme as a file

`MainWindow._save_theme_file` writes the active theme, the one **Follow system** resolved to
included, with `write_theme(..., sweep_stale=False)`: the theme chosen, not the Midnight that
§ 4.9 paints behind the Save dialog. A built-in theme is named "My Midnight" and so on,
because § 4.8 refuses a built-in name. The Save dialog suggests `lwsm-theme.json` in
Documents, and adds `.json` to a bare name, as *Export profile* does. Like it, it refuses to
write over the project list or its backup. The chooser is the seam `choose_theme_to_save`.

### 4.13 The profile

When the stored theme id names an imported theme, `profile.extras_payload` writes a third
optional top-level key, `imported_theme`, holding `theme_payload`. It takes the theme as a
new argument, `theme: ThemeFile | None = None`.

`profile.read_extras` reads it with `parse_theme` into `ProfileExtras.theme`. A refused theme
refuses the whole import, like any other refused extra (LWSM-1558 INV-4). A theme is dropped
with a log line when the profile's `preferences` are absent or name another id: the app
writes neither.

The theme is a preference, so it is used only on a Yes to the question that LWSM-1558 asks.
That question is always asked inside `_in_readable_theme()`. When the profile holds a theme,
it is asked in § 4.9's dialog, and adds the theme's name and each of § 4.9's three items that
applies, the replacement included. The seam `confirm_profile_preferences` takes the
`ProfileExtras` for this. Yes and No keep their names, and No stays the default.

On Yes, and only once the projects are saved (LWSM-1558 INV-8), `apply_profile_extras`
stores the theme and rebuilds the menu before `apply_preferences` runs. If storing fails,
`theme` is left out of the values applied, so the current theme stays, and the message
says so. `ConfigFileNotDurable` is not such a failure (§ 4.8 step 5). A theme with a built-in
theme's name is not named in the question and counts as one that could not be stored.

### 4.14 The guide

`docs/making-a-theme.md`, written for someone who has never edited such a file:

- the steps: save the theme on screen, edit the file in a plain text editor, change the
  name, import it, and repeat;
- a table with one row per token, in `TOKENS` order, saying what it paints, and saying
  so where nothing uses it yet;
- how a colour is written, and what "4.5 to 1" means;
- how to check readability: import it and read the warning;
- what each common refusal means, Ctrl+Shift+T, and how to share or remove a theme;
- a complete example file.

**&How to make a theme** opens the page on GitHub, on the `main` branch, through the
window's `open_url` seam. If the desktop opens nothing, § 4.9's dialog gives the address.

## 5. Invariants

- **INV-1** — Only a value matching § 4.1's pattern becomes a colour, and the name never
  reaches a style sheet.
  *Test:* `tests/test_themefile.py`, one valid file per case with one colour replaced:
  `red`, `#fff`, seven digits, `#12345g`, `#112233;}`, a trailing newline, full-width
  digits, a number, `null`; each is refused naming that token. `tests/test_theme.py`, two
  imported themes that differ only in name give equal `style_sheet()` text, one named
  `} QLabel { color: red`.
  *Breaks when:* the pattern ends in `$`, or `QColor` decides what is valid.

- **INV-2** — `read_theme` on any file returns a theme or raises `ThemeRefused`, and does
  not wait.
  *Test:* `tests/test_themefile.py`: a pipe with no writer, a folder, a missing file, one
  byte over the cap, invalid UTF-8, nesting that raises `RecursionError`, `NaN`, a list,
  a repeated key inside `colours`, `true` as `schema_version`, 1 as `is_dark`, and a deeply
  nested value as a colour.
  *Breaks when:* a refusal calls `repr` on a value that is not a string, or
  `FileNotFoundError` is let through.

- **INV-3** — A refused or cancelled import changes nothing: no file, menu entry, active
  theme or saved setting.
  *Test:* `tests/test_mainwindow.py`, a refused file, a built-in name in another letter case,
  and a hard-to-read file answered Cancel; the themes folder does not exist afterwards, the
  menu is unchanged and `save_theme` is not called.
  *Breaks when:* the store saves before the question.

- **INV-4** — `TOKENS` is the colour fields of `Theme`, and a file made for this version stays
  readable: a token outside the first version's list has a fallback inside it.
  *Test:* `tests/test_theme.py` compares `TOKENS` with the dataclass's fields and the
  fallbacks with a frozen copy of the first list. `tests/test_themefile.py` adds a token with
  a fallback by monkeypatch and reads § 4.1's file.
  *Breaks when:* a field is added to `Theme` without a fallback.

- **INV-5** — An unknown key never refuses a file and is named in a note; `high_contrast: true`
  is such a key and the imported theme has `high_contrast` False.
  *Test:* `tests/test_themefile.py` and `tests/test_theme.py`, with that key, an unknown colour and
  an unknown nested object.
  *Breaks when:* the flag is copied from the file, or an unknown colour's value is checked.

- **INV-6** — The app and the build judge the same pairs: `shortfalls` is empty for every built-in
  theme at its own floor, and reports each pair of § 4.6's table when its two colours are made
  equal.
  *Test:* `tests/test_theme.py`, over `THEMES`, then over every pair of the table, setting the
  first token to the second's colour and looking for that pair in the result.
  *Breaks when:* a pair is left out of `shortfalls`, or a surface is left out of the loop.

- **INV-7** — The warning names every shortfall, an unreadable theme can still be imported, and
  Cancel is what Enter and Escape choose.
  *Test:* `tests/test_themedialog.py`, a theme with every colour the same: one line per shortfall,
  the default button is Cancel, Escape rejects. `tests/test_mainwindow.py`, answered Import: the
  theme is stored and active.
  *Breaks when:* the list is capped, or the first button added becomes the default.

- **INV-8** — One key press restores a readable theme: with every colour the same and that theme
  active, Ctrl+Shift+T makes Midnight the active and the saved theme.
  *Test:* `tests/test_mainwindow.py`, a real key event on the shown window and again from a focused
  field of a non-modal dialog, then from each window that stays open while the main one is in the
  tray; the application palette and the `save_theme` seam are read.
  *Breaks when:* the shortcut is set only on the menu's text, or the entry is disabled.

- **INV-9** — No question of this item is drawn in an imported theme, and the active theme is back
  after it, whatever the answer or an exception.
  *Test:* `tests/test_mainwindow.py`, an imported theme active; each question seam, both
  choosers, a refusal and a failure included, records the application palette and the window's style sheet when called,
  then answers no, answers yes, or raises. The saved file holds the imported theme's colours.
  *Breaks when:* the seam is called outside `_in_readable_theme`, or the restore is not in a
  `finally`.

- **INV-10** — A stored theme that is missing or refused at start opens the app in Midnight with a
  notice, and leaves `settings.json` byte for byte as it was.
  *Test:* `tests/test_main.py`, `build_window` with the theme file deleted, truncated and renamed
  inside; the notices, the palette and the settings bytes are read.
  *Breaks when:* only the log says so, or the fallback is saved.

- **INV-11** — The store holds at most `MAX_STORED_THEMES` files, a replacement is allowed at the
  limit, a file is used only under its own id, and neither saving nor removing touches a
  symlink's target.
  *Test:* `tests/test_themefile.py`, at the limit: a new name refused, a stored name saved; a copy
  under another file name refused; a symlink at a theme's path: save refused, remove unlinks it,
  the target's bytes unchanged; a save that raises `ConfigFileNotDurable` leaves the theme in
  `themes`.
  *Breaks when:* the limit is checked before asking whether the theme is already there.

- **INV-12** — Removing the active theme leaves Midnight active and saved; removing another leaves
  the active theme alone; a refused file can be removed; a file that may be the only copy is never
  deleted for good.
  *Test:* `tests/test_mainwindow.py`, each of these, a bin that refuses, and a removal that fails;
  `tests/test_themefile.py`, a stored file changed since it was read.
  *Breaks when:* the theme is dropped from memory before the file is gone, or a refused file is
  unlinked.

- **INV-13** — A profile exported with an imported theme active restores it on a computer without
  it on Yes, and stores and changes nothing about themes on No or when the projects were not saved.
  *Test:* `tests/test_main.py`, export from one config folder and import in another, answered Yes
  and No, and once with the theme renamed to `Midnight` and `preferences` naming its new id: the
  projects load, no theme is stored or changed and the message says it could not be stored;
  `tests/test_mainwindow.py`, a refused project save records no store call.
  *Breaks when:* the preferences are applied before the theme is stored.

- **INV-14** — The profile's new key is additive: `load_projects` reports no reason for it and keeps it
  in `LoadResult.unknown`, which is what 0.7.0 does with it.
  *Test:* `tests/test_registry.py`, an exported profile holding the key; a conformance test the
  existing loader already passes.
  *Breaks when:* the key moves inside `projects` or raises `schema_version`.

- **INV-15** — The Theme menu's own entries have distinct keyboard letters, and a theme's name makes
  none.
  *Test:* `tests/test_mainwindow.py`, a stored theme named `Salt & Pepper`; the letters of the menu are
  collected from its texts, and that entry shows one `&`.
  *Breaks when:* a name is passed to `addAction` as it is.

- **INV-16** — The guide's table lists exactly `TOKENS`, in order, and its example is accepted with no
  note and no shortfall.
  *Test:* `tests/test_docs.py`, reading the page's table and its JSON block.
  *Breaks when:* a token is added, renamed or removed and the page is not.

## 6. Failure modes

- **The settings file refuses the save** after an import: the theme is stored and shown, and the
  banner says the choice could not be saved, as for a built-in theme (`_save_setting`). At the next
  start the old theme shows and the new one is in the menu.
- **A stored file is edited by hand while the app runs**: nothing changes until the next start, but
  importing over it asks first, and removing it uses the bin.
- **It is edited into an unreadable theme**: it loads with no warning, because the check runs at
  import. Ctrl+Shift+T is the way back.
- **A stored file vanishes while the app runs**: the theme stays until the app closes, then INV-10.
- **A later version ships a built-in theme with an imported theme's name**: both are listed. Their
  ids differ, and the name check runs only at import.
- **The chosen file is on a slow network drive**: the window waits for the read, as a profile import
  does.
- **An unexpected error** in a menu action is caught, logged and shown in § 4.9's dialog, because Qt drops an exception that escapes there.

## 7. Tests

INV-1 to INV-16 each name their tests, and § 10 lists them. New files: `tests/test_themefile.py` (core, no
display) and `tests/test_themedialog.py`. Every test is seen red against a tree without the code it
guards, except INV-14's, which says in its docstring that it is a conformance test. The window tests
inject `theme_store`, both choosers and the question, so none opens a real dialog or writes to the
developer's own folder. `test_the_picker_offers_every_theme_grouped_light_dark_assistive` changes for
the new entries and separators.

## 8. Alternatives considered (and rejected)

- **Refuse a theme below the floors**: decided against (§ 3). What is readable differs per person.
- **Accept a Qt style sheet**: far more freedom, but it can hide controls and load files, and could not
  be checked.
- **Keep the user's own file and remember its path**: deleting a download would lose the theme.
- **A readable id made from the name**: a name in another script would give an empty one, and two names
  could give the same one.
- **A random id**: importing an edited file would add a second theme each time, and a profile's theme
  could not be recognised.
- **"Keep this theme?" with a timer that goes back**: a time limit is hard on someone reading through a
  magnifier, and it helps only at import.
- **Theme only the dialog**: measured not to work under a parent with a style sheet (§ 4.9). A dialog
  without a parent does take a palette, but loses its tie to the main window.
- **A separate starter file**: a second copy of the colours to keep right. Saving the theme on screen
  gives a working file that already looks like something the user chose.
- **Put the theme inside the profile's `preferences`**: `read_extras` refuses a key there that is not in
  `PORTABLE_KEYS`, and those are the keys of `settings.json`.
- **Ship the guide inside the app**: it would need a viewer; the browser already has the user's own zoom.

## 9. Out of scope

- An editor inside the app, a gallery, and downloading themes — deferred; not yet queued.
- An imported theme as a **Follow system** choice — deferred; not yet queued.
- Imported themes other than the one in use in a profile — deferred; not yet queued. Each can be saved
  as a file.
- Translating the reasons `themefile.py` builds — tracked by LWSM-1478. The dialog's own words, § 4.2's
  included, are translatable from the start.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 | `tests/test_themefile.py`, `tests/test_theme.py` |
| INV-2 | `tests/test_themefile.py` |
| INV-3 | `tests/test_mainwindow.py` |
| INV-4 | `tests/test_theme.py`, `tests/test_themefile.py` |
| INV-5 | `tests/test_themefile.py`, `tests/test_theme.py` |
| INV-6 | `tests/test_theme.py` |
| INV-7 | `tests/test_themedialog.py`, `tests/test_mainwindow.py` |
| INV-8 | `tests/test_mainwindow.py` |
| INV-9 | `tests/test_mainwindow.py` |
| INV-10 | `tests/test_main.py` |
| INV-11 | `tests/test_themefile.py` |
| INV-12 | `tests/test_mainwindow.py`, `tests/test_themefile.py` |
| INV-13 | `tests/test_main.py`, `tests/test_mainwindow.py` |
| INV-14 | `tests/test_registry.py` |
| INV-15 | `tests/test_mainwindow.py` |
| INV-16 | `tests/test_docs.py` |
| `themefile.py` and `contrast.py` import no QtWidgets, and `themedialog.py` holds no colour | `tests/test_layering.py`, once each is on its lists |
| The new sentences reach the translator | `tests/test_translatable.py`, except the reasons in § 9 |
| A second copy of the contrast arithmetic | **nothing** |
| The guide and the warning are plain enough | **nothing** — a judgement |

## 11. Cross-doc impact

- `docs/specs/LWSM-1558-profile-preferences.md`: § 4.1 (the third key), § 4.3 (`ProfileExtras.theme`), § 4.5
  step 3 (the question) and the apply order. Amended with the build.
- `docs/design.md`: the profile and the config files; the ThemeManager entry.
- `docs/design-look-and-feel.md`: imported themes beside the palettes.
- `docs/design-accessibility.md` and `docs/standards/testing-overrides.md` § T8: the floors bind every
  **built-in** theme; an imported one is measured and warned about.
- `docs/standards/coding-overrides.md` § O1: the UI list gains `themedialog.py`.
- `docs/claude/module-map.md`: the new modules, and `contrast.py`'s move.
- `docs/claude/traps.md`: § 4.9's measurement.
- `README.md`: the themes bullet, with a link to the guide.
- `CHANGELOG.md` `[Unreleased]`: one entry.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1630-custom-themes-loop-log.md`. That file is not published.

## 13. Migration / compatibility

- **0.7.0 with a settings file naming an imported theme** opens in Midnight. It logs the unknown id,
  shows no notice, and ticks no theme in its menu. It leaves the id in the file until the user picks a
  theme there, so going back to this version brings the imported theme back.
- **0.7.0 does not read the `themes` folder** and does not change it.
- **0.7.0 reading a profile with `imported_theme`** imports the projects only, as it does for every
  profile key it does not know (INV-14).
- Nothing existing is migrated, and `settings.json` gains no key.
