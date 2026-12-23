# LocalWebServerManager — Accessibility

> **Status:** Split out of [`docs/design.md`](design.md) on
> 2026-08-20 (LWSM-1157), which had reached 1223 lines and whose
> rule-14 gate capped at three loops without converging. The
> section below is that document's § Accessibility, **moved
> verbatim** — no promise, no check-table row and no non-negotiable
> changed in the move. What did change is the citations that
> crossed the new boundary: references to § Tokens, not colours
> and § Look and feel now name their file, and references to
> § Components name theirs.
> **Phase:** B — Design.
> **Source of truth for:** *what is* — who this app is built for,
> what magnifier use demands of the layout, and the check table
> that is the acceptance surface for every accessibility item.
> **Companion:** [`design-look-and-feel.md`](design-look-and-feel.md)
> defines the tokens whose contrast the floors below are stated
> against. `docs/standards/testing-overrides.md § T8` carries four of the
> checks below as executable tests. The rest of the design —
> architecture, components, detection, data flow, ADRs — stays in
> [`design.md`](design.md).

## Accessibility

**The primary user is partially sighted and reads with a screen
magnifier** (user, 2026-08-03). That is not a compliance
checkbox on this project — it is a description of who the app is
for, and it changes the layout, not just the settings screen.

### What magnifier use actually demands

A magnifier shows a small window onto the screen, and the user
pans it. Everything below follows from that one fact:

- **Status is a word first, a colour second.** A coloured dot is
  a small target carrying the most important information in the
  app — the wrong way round for someone panning a lens. Each row
  leads with the **state spelled out** ("running", "port
  blocked"). The full rule and its test are *Never colour alone*
  below; what magnifier use adds is that the word must come
  **first in the row**, not merely be present somewhere in it.
- **Related information sits together.** A project's name, state,
  port, browser picker and controls are adjacent and readable **within one lens
  view — a 600 logical-pixel-wide window at the row's height, at
  100 % text size**,
  which is the budget the layout test asserts against — never name
  on the far left and state on the far right,
  which forces a pan and a memory test. This tempers the usual
  "generous spacing" advice: vertical rhythm stays generous,
  horizontal sprawl does not.
- **Feedback appears where the action happened.** A message in a
  far-off status bar is invisible to someone whose lens is on a
  button. Errors surface **next to the row that raised them**, not
  in a corner. Confirmations are the next bullet's, and land
  differently — a dialog is placed by the compositor, not by us.
- **Confirmations are parented to the window and centred on it**, so
  the compositor opens them over the list the user is working in
  rather than somewhere they have to go hunting for — a confirmation they cannot
  find is a confirmation they will dismiss blind. Note the mechanism:
  this is **not** `move()` on a dialog. Under Wayland an application
  cannot position its own window, and ADR-0007's KWin path
  deliberately skips transients so it never places a dialog. Modal
  parenting is what the framework will honour; anything stronger
  is a promise the platform refuses.

  **And modal parenting delivers less than this bullet claimed until
  2026-08-19.** Measured while closing LWSM-1032, against the pinned
  PySide6 6.11.1: Qt centres a `QMessageBox` on the parent's WINDOW,
  not on the parent widget. A box parented to the last of four rows
  and a box parented to the window produced the identical screen
  rectangle, overlapping the middle two rows and neither of the
  outer two. So "over that widget" is not something this application
  can promise for any particular row, and the bullet above now says
  *parented to the window and centred on it*, which is what Qt
  actually does. The check row below was narrowed to match; what is
  testable is that the dialog lands over the project list rather than
  in a corner of the screen, and that it is **application**-modal.

  **Not "modal to the window"** — that is Qt's `WindowModal`, which
  blocks `MainWindow` alone. A `QMessageBox` is
  `ApplicationModal` from construction, measured 2026-08-19, so this
  is a property to assert rather than one to add.

  **A confirmation raised with the window hidden in the tray shows and
  raises the window first**, so there is a list for it to land over.
  Three can: Stop all from the tray menu, the offer to start last
  session's servers, and a trust prompt one of those starts raises
  (LWSM-1035). The window comes back; the dialog is not orphaned.

  **The alternative was considered and declined** (user, 2026-08-19):
  an inline confirmation on the row would satisfy the original wording
  exactly, and it would stop the trust prompt being modal — a user
  could start a second project while one is waiting for an answer,
  which is a change to ADR-0007's threat model rather than to this
  section's layout advice.
- **The wheel scrolls; it never changes a value.** Someone scrolling
  a list cannot see what the pointer is passing over outside the
  lens, and Qt's own combo and number boxes change on the wheel: a
  scroll over a row's browser picker changed that project's browser
  and saved it (LWSM-1637). Every combo box, number box and the like
  comes from `controls.py`, whose versions pass the wheel on to the
  list behind.
- **The window does not change size under the user.** Through a lens a
  moved edge or button is a lost place. The smallest size follows only
  the projects in the list, their names, the language, the text size
  and the screen, never a project's state. What it adds to the window,
  or the open log panel does, is taken off again when it can be, and
  is never saved as the user's size. A maximised or tiled window is
  left alone, and where the rows do not fit the screen the list
  scrolls sideways instead (LWSM-1637). Nor does a state move a row's
  buttons: a state too long for its column wraps, and every row keeps the
  height the longest one needs (LWSM-1659).
- **One key never throws work away.** Escape asks before it drops the
  changes in the Custom actions window or a list in Preferences, or
  more than one other change there or in the action form, with *Keep
  editing* the default, and a quit then leaves the app open. A logout
  asks nothing where Qt can tell it is one, which is on X11. A held
  Enter acts once (LWSM-1637).
- **Nothing important is hover-only, so nothing is icon-only.**
  Hover states are easy to miss at magnification and impossible to
  discover by keyboard. Every affordance is visible at rest — which
  settles glyph-faced buttons rather than leaving them to taste: a
  glyph's meaning would live in its tooltip, and a tooltip is the
  hover this bullet refuses. **If one is ever added it carries both
  a tooltip and an accessible name.** That is a floor and not a
  licence; neither gives a magnifier user back what being visible at
  rest gives them. Folded in here on 2026-09-02 from § Everything
  else, which is excluded from the exhaustiveness rule below and so
  was the wrong home for something that obliges anything.

### The non-negotiables

**A high-contrast theme ships as a first-class option**, beyond
the six aesthetic ones: maximum-contrast text, heavy borders, a
thick focus ring, no decorative subtlety. Available in light and
dark — `highcontrast-light` and `highcontrast-dark` in
`design-look-and-feel.md` § Look and feel's table. This is an
assistive tool, not a seventh colour scheme, and it is not allowed
to regress: these two clear **7:1** (WCAG AAA)
against the 4.5:1 the other six must meet, so a change that
quietly softens them fails the build. `testing-overrides.md § T8` already
carries that floor — it names 4.5:1 for every built-in theme and 7:1 for
these two — so it needs no amendment, and the row below points at
its check rather than asking for a second one. (Until 2026-08-19
this said T8 "today states one threshold for all themes" and that
LWSM-1031 would land the amendment. LWSM-1031 landed it; the
sentence was left describing the world before it.)

**An in-app text-size control**, independent of the desktop's
scaling — 100 % to 200 % — because desktop-wide scaling is a
blunt instrument when only one window needs to be bigger. The
layout must **reflow** as the text grows and must never **clip**: a
`QLabel` does not elide by default, it cuts, and the missing
characters leave no trace at all. The check runs at 200 %, the
widest the text goes and so the case that clips first; the steps
between are not separately asserted.

**A dialog's form scrolls where the screen has no room for it**, and
its buttons stay in view outside the part that scrolls (LWSM-1653).
What the keyboard reaches is scrolled into view, and the part that
scrolls is not a Tab stop of its own. Where the screen is too narrow,
each field goes under its label, the buttons go one above another, and
a check box's words take more lines, so nothing needs a sideways
scroll. A refusal grows the window, as far as the screen allows, and is
shown with the field it is about.

**Eliding is a different act, and it is allowed.** The row has a
width budget — § What magnifier use actually demands holds a row to
one lens view, at 100 % text size — and a long project name spends
it, so the name and browser cells are capped and cut with an
ellipsis on purpose. What that costs must be recoverable: **where
text is elided the whole string stays reachable, in a tooltip and in
the accessibility tree.** Which mechanism meets that second half
differs by control, and both are correct: the row's own accessible
name is built from the full project name, so it carries the whole
string while the name label inside it reads the cut one;
the browser combo elides only when it paints and its item text stays
whole, so a screen reader is already read the full name. Elision is
a fitting concern and must never reach a control's name, the
picker's description or the row's announcement, so every control is
named, or for the browser picker described, from the full project
name rather than from the rendered one.

Until 2026-09-02 this said "never clip or truncate", and that the
200 % test asserted no text was elided. Both were wrong: the app has
elided deliberately since LWSM-1174, and that test measures each
cell against the string it actually renders, which is the elided one
— so it has always been a clipping check and never an elision one.
The rule the app follows is the one now written above.

**Never colour alone.** The commonest colour blindness is exactly
red/green. Every state the app can display carries **at least three
signals** — the word, a distinct glyph, and colour — and the set it
quantifies over is **what the row can render today**: ADR-0004's
seven, all derived since LWSM-1011. Two more render without
being derived states at all: `unknown`, which has its own token, and
`stopping`, which `design-look-and-feel.md` § Tokens, not colours
deliberately gives none and which therefore falls through to the body text colour.

**So `stopping` carries two signals, not three, and that is the
decision rather than a gap** — a colour of its own would say a
transient overlay is a state derived from observation, which is
exactly what `design-look-and-feel.md` § Tokens, not colours
refuses. The word and the glyph still distinguish it, which is what
the greyscale test checks. Every other displayable state carries all
three.

The test is blunt: *the status list must be fully readable in
greyscale* — compared over the **state cell**, which for this purpose
is the painted glyph column plus the state label, measured together
from the row's left edge. They are not one widget: the glyph is
painted by the row (LWSM-1071, so it stays out of the accessibility
tree) and the word is a `QLabel`. A comparison of the label alone
would miss the glyph, which is one of the three signals.

**Focus is unmissable.** A thick, high-contrast focus ring on
every focusable widget in every theme — the magnifier user's
"where am I?" depends on it entirely. The app never steals focus
from what the user is reading.

**Contrast.** Every text-on-background pair in **every built-in** theme
meets **WCAG AA** — 4.5:1 for text, and 3:1 for the non-text
indicators that carry state and for every control's outline
(LWSM-1337). No large-text tier: nothing here
designates a pair as large text, and the check carries the two
floors and no third, so a 3:1 heading would satisfy this sentence
and redden the build. Contrast is
arithmetic, so this is a unit test over the palettes rather than
a matter of taste, and **a new theme cannot be added without
passing it.** The adopted finbreak palettes are checked on
arrival, not assumed: any pair that falls short is adjusted here
and the divergence recorded, since the source app had its own
reasons for its values. **A theme the user imports is measured by the
same arithmetic and warned about, never refused** (LWSM-1630): what is
readable differs per person, and Ctrl+Shift+T is the way back.

**Full keyboard operation.** Every action — start, stop, restart,
open, rescan, centre on screen, custom actions — is reachable
without a mouse, with
a visible focus ring that meets contrast on every theme. Tab
order follows visual order. No action is available only via
double-click, hover, or a tray icon.

**Screen readers.** Every interactive widget gets an accessible
name, and a description (`setAccessibleName` /
`setAccessibleDescription`) where the name is not self-explanatory —
`coding-overrides.md § O8` clause 1 sets that condition, and this section does
not widen it. Status reaches a screen reader as
the same text *Never colour alone* already requires, so Orca
announces "running, port 5005, named project-b" rather than an unnamed
icon — no separate accessibility-only string to drift, with the one
exception § Eliding governs: where a cell renders a cut string the
announcement keeps the whole one, so there the accessible text is
deliberately not the rendered text. The other exception is a starting
row's elapsed time: the row shows `starting` and, after the port, `12s`,
and is spoken as `starting` (`starting, usually about 40 seconds` once its
usual time is learned, LWSM-1403), then `starting (slow)` once past the threshold. A state
change announces itself once, not on every poll, and a counter
changing every second would not. A message that appears away from the
focus is also said: why a window refused **OK**, a failed update
download, a new version found at start-up. A refused **OK** puts the
focus in the field to correct (LWSM-1637).

**Respects the desktop, not our preferences.** System font family
and size, honouring the desktop's font scaling and high-DPI
settings rather than pinning pixel sizes — the in-app text-size
control multiplies that, it does not replace it. The desktop's size
is read at start: a desktop font change made while the app is open
applies at its next start, because the bundled Qt delivers no event
for it (measured 2026-10-01, LWSM-1346). The text-size control covers
a change mid-session. No animation
conveys information, and any decorative animation honours a
reduce-motion preference.

**Targets.** Clickable targets no smaller than 24×24 logical
pixels at 100 %, scaling with the text-size setting rather than
staying fixed while the text around them grows. **Growing is the
half with teeth**, and it is what the check has to look at: a target
pinned at 24×24 satisfies "at least 24 at every step", and being
pinned is precisely what this forbids. Deliberately no second fixed
number — the rect follows the font metric rather than the
percentage, so it does not simply double (measured 2026-09-02), and
a stated 48×48 would be a promise the layout does not keep.

**This is tested, not asserted** — and the list is exhaustive on
purpose, because an accessibility claim with no test behind it is
decoration. `docs/standards/testing-overrides.md § T8` carries **four** of
the checks: contrast arithmetic across every theme, keyboard
reachability of every action, accessible names on every
interactive widget, and nothing clipped at 200 %.

The remaining promises above needed surfaces T8 does not have, and
LWSM-1032 landed them alongside the four:

| Promise | How it is checked |
|---|---|
| Readable in greyscale (never colour alone) | every state's rendered **state cell** differs from every other after a luminance-only transform, thresholded to ink-or-no-ink. Not the whole row: button enablement differs by state, so a whole-row comparison passes without the state cell rendering anything distinct — measured 2026-08-19, and greyscale alone is not enough either, since two colours of different luminance are two different greys |
| High-contrast pair clears 7:1 | **already covered by `testing-overrides.md § T8`**, whose contrast check is parametrised across themes and applies the stricter floor to `highcontrast-light` / `highcontrast-dark`. Listed so the promise stays traceable, not so a second assertion gets written |
| Focus ring drawn, thick, and meeting contrast, on every focusable widget in every theme | render each kind of focusable control unfocused and focused. The row paints its own ring: in the default theme, assert the focused render changes more pixels than the row's perimeter and that the ring is painted in the `accent` token, whose contrast a palette check holds in every theme. Every other control — a button, the filter box, the browser picker, a spin box, a list and a check box — takes the ring `OutlineStyle` paints over Fusion: in every theme, move focus with a real Backtab, assert the first changed pixel is at the control's edge, and hold that pixel at 3:1 against the control's fill and against the window. **Thick** means at least the row's width, which follows the text: assert the run of changed pixels from the edge is at least `focus_ring_width` at 100 % **and** at 200 % text (LWSM-1349). Rendered rather than computed: a check over palette pairs passes on a theme whose ring is never drawn (LWSM-1292), and a child widget can paint over a ring's inner edge (a list's viewport, a spin box's text field). The edge clause stops the filter box's text cursor passing for a ring |
| Every outline clears 3:1, and high-contrast borders are heavy | assert the `border` token clears 3:1 against `window`, `base` and `alt_base` in every theme, and render each control and a styled-panel frame unfocused and assert its edge pixel **is** the `border` token. The second half is the one that can fail on screen: Fusion outlines in a shade of the window colour, so a token check alone passed while high contrast's outlines were near-invisible (LWSM-1337). **Heavy** is met by colour, not width: the resting outline is 1 px in every theme, and in the high-contrast themes it is black or white, at full contrast. A disabled control's outline dims with its label |
| A description where the name is not self-explanatory | assert the browser picker's accessible description names its project, read from the accessibility interface rather than the widget property: a property check can pass while nothing is announced. It is the one control whose name cannot, because a combo box reports its current text as its name (`CLAUDE.md`'s `QComboBox` trap). `testing-overrides.md § T8`'s check covers names only. Whether some other name needs a description is a reviewer's judgement under `coding-overrides.md § O8`, and no test makes it (LWSM-1293) |
| Targets ≥ 24×24 at 100 %, scaling with text size | measure every clickable widget's hit rect at 100 % **and** at 200 %: none below 24×24 at 100 %, and every one strictly larger at 200 % than at 100 %. The second half is the one that can fail — a target pinned at 24×24 passes "≥ 24 at each step", which is the defect the promise names. Not a fixed 200 % threshold: the rect follows the font metric, so it does not double |
| A state change announces itself once, not per poll | count accessibility notifications: exactly one across a real state change, and zero across N polls with no state change |
| No animation conveys information, and reduce-motion is honoured | assert no animation object exists across a real state change — there are none to suppress, so both halves hold together, and the row fails the day one is added |
| Confirmations appear over the list, and are application-modal | assert `windowModality() == ApplicationModal`, and that the dialog's screen rect overlaps the row list — the *result*, never that a parent was passed (ADR-0007). Narrowed from "overlaps the raising widget's" on 2026-08-19: Qt centres on the parent's window whichever widget is passed, so the original could not pass for the first or last row of a list long enough for the dialog to miss them — at one row it passes, which is exactly the fixture size that would have hidden this — and no code change would have made it (LWSM-1032). **The rect half is an assertion about Qt's own centring, taken headless, and cannot speak for the compositor** — under Wayland placement is KWin's (ADR-0007) and degrades honestly. The modality half holds on every platform |
| A question whose text can be long, such as one before a launcher or a command, keeps its buttons on the screen | on an 800 by 600 screen, at normal and at doubled text, assert the buttons are inside the dialog, the dialog inside the screen, and the end of the text reached by keyboard; and that words above the buttons say there is more below, until the end is in view |
| Every dialog opens whole on a narrow screen | on an 800 px wide screen, at 100 %, 150 % and 200 % text, in English and in a made-up longer language, assert that at the size it opens at no label, button or check box has less room than its words need, nothing scrolls sideways, and the buttons are inside the window. Then, in a window lower than its form, Tab and Shift+Tab from the buttons show each control they reach, and a refusal is in view with its field |
| A confirmation raised with the window hidden shows it first | with the window hidden in the tray, raise each of the three and assert the window is visible when the dialog is asked |
| The state word is first in the row | assert the state label's x-position precedes every other cell's |
| Related information fits one lens view | assert name, state, port, browser picker and controls all fall inside a 600 px-wide window **at 100 % text size**, less the room kept after the port for the CPU and memory figure: the user chose that place knowing it widens the row past the band (2026-11-30, LWSM-1556), with the longest name on record and the picker shown together: either alone passes against a row that is too wide (LWSM-1294). Deliberately not held at 200 %: the text doubles and the row with it, which is the control doing its job — wrapping the row to preserve the number would put the state and its controls on different lines, which is the pan this budget exists to prevent |
| Elided text keeps its full string | where a cell renders a cut string, assert its tooltip holds the whole one, and that the whole string reaches the accessibility tree — by the row's own accessible name for the name cell, and by the control's own untruncated item text for the browser combo. And that **every** control in the row is named, or for the browser picker described, from the full text rather than the rendered text. The last clause is the one that failed in practice: the controls read the label back, which has been the elided string since LWSM-1174, so a screen reader was given four identically-truncated names whose whole purpose is telling one project's buttons from another's. A short-named fixture cannot see it, because there the two strings are equal |
| Feedback appears next to its control | assert an error's rect overlaps the row that raised it |
| The wheel never changes a value | turn the wheel, through the window system, over the browser picker, the custom action form's kind box and each Preferences number box: no value changes, and over the picker the list scrolls. And no module but `controls.py` builds or subclasses a Qt control the wheel changes, read from the source, so a new box cannot arrive without it |
| The window does not change size under the user | take a project through every state text, at 100 % and 200 % text: the window and its smallest size stay the same, nothing is cut off, and no button of any row moves, nor does a row's height, in any state or for any health answer, at 100 %, 150 % and 200 % text, in longer words and from right to left (LWSM-1643, LWSM-1659). A failed row alone is taller, for the **View output** button under it. A project with a long name widens the window, and taking it away gives back the user's size, as closing the log panel does; that size is also what is saved. A size the user chose since, a maximised window and a tiled one stay as they are, also when the first project arrives. On a small screen the smallest size stays inside it, the larger size is still what is saved, and moving to a row shows where the row starts |
| One key never throws work away | leave the Custom actions window by Escape, Cancel and its close button with a change made: one question, *Keep editing* its default. The same for its form and Preferences with two fields changed, or one list in Preferences. Quit from the tray with such a window open, and keep editing: the app stays open; end the session: nothing is asked. A repeated Enter, sent to each kind of button, presses none |
| A message away from the focus is said | assert one announcement holding the text shown, for each way the Custom actions and Start command windows refuse **OK**, each failed update, and an update found at start-up; and that a refusal leaves the focus in the field it is about |
| Nothing important is hover-only, so nothing is icon-only | assert every clickable widget says what it is at rest — visible text or a non-empty accessible name, with no pointer over it — and that every menu entry has text. Stated as what the check RUNS: it was described here as a hover-free *reachability* assertion until 2026-09-02, which is a different test and would have duplicated T8's keyboard row while deleting the only window-wide naming check. This is also where the accessible-name half of the icon-only floor is met; the tooltip half has no assertion because there is nothing to drive — measured 2026-09-02, the only text-less clickable widget is the filter box, an input rather than a button |
| Right to left reads as well as left to right | in a made-up language of Hebrew and one of Arabic letters, at start, following the system and after a switch: assert the cells and the Tab stops go from right to left, the focused control is in view and where it is drawn, the window keeps its place, each field for a path, command, address or port and the output reads from the left, no text on screen holds an escaped or refused mark, and a path, an address and a name with a sign at its end are drawn as written |
| Focus is never stolen | drive a poll cycle during editing; assert focus did not move |
| System font and scaling honoured | assert no widget pins a font family or pixel size, **and that a change to the application font reaches a row's labels and buttons** — measured by `fontMetrics()`, the metric the widget paints with, never by a width the row derives from its own font. Not-pinning is not sufficient: QStyleSheetStyle resolves a font onto every descendant, so with a style sheet installed an application font change reaches the window and stops there (`design-look-and-feel.md` § Look and feel). **And that the text-size control multiplies the desktop's size rather than replacing it**: under two different desktop font sizes, 200 % is twice each one. One size is not enough, because a control that set a fixed size per step matches it by coincidence (LWSM-1291) |

**Every promise in § What magnifier use actually demands and
§ The non-negotiables appears in one of those two lists** — those
two subsections, and § Read from right to left, not § Everything
else below, whose contents are
taste rather than promises. That is what makes the section
trustworthy: not that every test predates the promise it holds —
LWSM-1032 landed the table's rows — but that a promise cannot be
added here without a row appearing beside it. A claim with neither is decoration, and
reviewing this section means checking that the two lists still
cover it.

### Read from right to left

In a language such as Hebrew or Arabic (LWSM-1551):

- **The whole window mirrors**, and Tab, the arrow keys and the focus ring
  with it. Its place on the screen does not.
- **What a program reads stays left to right**: the output, and every field
  holding a path, a command, an address or a port.
- **A value inside a sentence reads as it is written.** The app puts
  direction marks round it (`message.isolated`), as it is drawn and in such a
  language only. English, the log, saved files and copied text hold none, and
  one in outside text still shows as U+FFFD.
- **A cell starts at the side its row is read from**, whatever letters the
  name in it has.

### Everything else

One accent colour used sparingly so it means something; no
gradients pretending to be depth, no bevels. A manager utility
should look like it belongs on the desktop it runs on, not like a
web page pretending to be an app.

