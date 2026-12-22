# Make your own colour theme

A theme is a small text file that lists the colours the app uses. You can
change those colours, load the file into the app, and share it. You do not need
to know any programming.

If your **Settings > Theme** menu has no **Import a theme...**, your copy of the
app is too old for this. Update it first.

## The quickest way

1. In the app, open **Settings > Theme** and choose the theme closest to what
   you want.
2. Choose **Settings > Theme > Save this theme as a file...** and save it
   somewhere you can find again. The app suggests the name `lwsm-theme.json`.
3. Open the file in a plain text editor, the kind used for notes. Do not use a
   word processor: it adds things the app cannot read.
4. Change the name near the top. If you saved Midnight, it says
   `"My Midnight"`. Put your own name between the quote marks.
5. Change one or two colours. [What each colour is for](#what-each-colour-is-for)
   says which is which.
6. Save the file.
7. In the app, choose **Settings > Theme > Import a theme...** and pick your
   file.

The app switches to your theme at once and remembers it. If something is wrong
with the file, the app tells you and changes nothing.

To change more, edit the same file and import it again. The app asks whether to
replace the theme of that name. Choose **Import**.

**If you cannot read the window, press Ctrl+Shift+T.** That brings back
Midnight, the theme the app starts with. If a question is open, press Escape
first.

## How to write a colour

A colour is a `#` and six characters, inside quote marks: `"#1b2a44"`. Each
character is a digit, or a letter from a to f. Colour names such as `"red"` and
short forms such as `"#fff"` do not work.

To find the code for a colour you like:

1. Search the web for "colour picker" and open one.
2. Choose a colour with it.
3. Copy the code labelled HEX. If it has no `#` at the front, add one.
4. Paste it between the quote marks in your file, in place of the old code.

Change only what is between the quote marks. Keep every comma, and leave the
words on the left as they are.

## What each colour is for

The words in bold are what the app calls that colour when it warns you.

| Name in the file | What you see in it |
|---|---|
| `window` | **The window background**, also behind buttons and dialogs |
| `base` | **The background of menus, lists and text boxes**, and of the small tips that pop up. Also the writing on selected text and on a button while you press it |
| `alt_base` | **The striped-row background**. Nothing uses it yet, but the app checks your text against it, so keep it close to `base` |
| `text` | **Ordinary text**, and the words on buttons and in menus |
| `muted_text` | **Quiet text**, such as the hint in an empty filter box |
| `accent` | **The highlight colour**: selected text, links, a button while you press it, and the thick **focus outline** that shows where the keyboard is |
| `accent_soft` | **The soft highlight colour**. Nothing uses it yet |
| `attention` | **Attention text**. Nothing uses it yet, but the app checks that it can be read |
| `border` | **The outline colour**: the thin lines around projects, buttons and boxes |
| `state_running` | **The word “running”** and its ● |
| `state_starting` | **The word “starting”** and its ◌ |
| `state_wrong_port` | **The words “running (wrong port)”** and their ▲ |
| `state_foreign` | **The words “running (foreign)”** and their ◆, for a project something other than the app started |
| `state_blocked` | **The words “port blocked”** and their ■ |
| `state_failed` | **The word “failed”** and its ✖ |
| `state_stopped` | **The word “stopped”** and its ○ |
| `state_unknown` | **The word “unknown”** and its ? |

Two other lines sit above the colours:

- `is_dark` is `true` for a dark theme and `false` for a light one, without quote
  marks. It only decides where the theme sits in the menu.
- `schema_version` is always `1`. Leave it alone.

## A complete example

This is a whole theme file, a warm dark brown. You can copy it into a new file
whose name ends in `.json`, and import it.

```json
{
  "schema_version": 1,
  "name": "Cocoa",
  "is_dark": true,
  "colours": {
    "window": "#2a1c17",
    "base": "#1f1410",
    "alt_base": "#33231d",
    "text": "#f5e9dc",
    "muted_text": "#b8a294",
    "accent": "#f0a85a",
    "accent_soft": "#7a5230",
    "attention": "#ff8a75",
    "border": "#a07a68",
    "state_running": "#2fbf4a",
    "state_starting": "#43abd7",
    "state_wrong_port": "#d59311",
    "state_foreign": "#b794dc",
    "state_blocked": "#f07a35",
    "state_failed": "#f0807a",
    "state_stopped": "#a3a3a3",
    "state_unknown": "#e6cf4a"
  }
}
```

## If the app says some colours are hard to read

The app measures your colours before it imports them. When two are hard to read
together, it lists them, like this:

> Quiet text on the window background: 2.79 to 1, needs 4.5 to 1

The number compares how light the two colours are: 1 to 1 is no difference at
all, and 21 to 1 is black on white. Text needs 4.5 to 1. Outlines need 3 to 1.

To raise the number, move the two colours apart: make the lighter one lighter,
or the darker one darker. The app may also say that two states “look too alike”.
Give those two clearly different colours.

**This is a warning, not a refusal.** Eyes differ, and you may know what suits
yours. Choose **Import** to use the theme anyway, or **Cancel** to leave
everything as it was. Pressing Enter chooses **Cancel**.

## If the app cannot use the file

The window **Theme not imported** lists what to put right. Nothing has changed.
Correct the file, save it, and import it again.

- **A typing mistake near a line.** Look at that line and the one above it. Every
  line in the list of colours ends in a comma, except the last. Quote marks must
  be the plain straight kind, `"`.
- **“This is not a theme file.”** You have picked another kind of file.
- **`colours` is missing or spelled another way.** The line above the colours must
  say `"colours"`, with a u.
- **A colour is missing, given twice, or written wrongly.** The message names
  the colour. Put its line back, delete the extra one, or write the colour as
  shown [above](#how-to-write-a-colour).
- **Something is wrong with the name.** It needs at least one letter or digit,
  and at most 40 characters. It cannot be the name of a theme that comes with
  the app, such as Midnight.
- **`is_dark` or `schema_version` is wrong.** Write them as in the example.
- **The file cannot be read, or is not UTF-8 text.** Open it in your text editor
  and save it again as plain text. If the editor asks for an encoding, choose
  UTF-8.
- **The theme was made for a newer version.** Update the app.

If nothing helps, save a theme from the app again and copy your colours into it.

## Keeping and removing themes

- The app keeps its own copy of each theme you import. You can move or delete
  your file. Editing it changes nothing until you import it again.
- You can keep 20 imported themes. To add another, remove one first.
- Capital letters make no difference in a name: “Harbour” and “harbour” are the
  same theme, and importing one replaces the other.
- To remove a theme, choose it under **Settings > Theme > Remove a theme**. A file
  you put or changed in the app's own folder yourself goes to the desktop's bin,
  where you can get it back.
- The copies are normally in the hidden folder
  `~/.config/localwebservermanager/themes`, where `~` is your home folder. A
  theme file you put there yourself is not used. Import it instead.

## Sharing a theme

Send someone the file. They import it as you did. If you no longer have the
file, choose the theme and save it to a file again.

A theme file holds only colours and a name. It cannot run anything, so it is
safe to import one from someone else.

To move to another computer, use **File > Export profile...** and, on the other
computer, **File > Import profile...**. A profile holds your project list and
your preferences, and it brings your imported theme along if you are using it at
the time. Say **Yes** when the app asks about preferences.
