"""LWSM-1005 INV-8, INV-8b — the core/UI split and the no-colours rule.

Both rules in `docs/standards/coding-overrides.md` are enforced by reading source rather
than by importing it: importing the module would only prove it does not reach
QtWidgets on the one path the import happens to take.

The import check parses the AST rather than grepping for the string. A
substring search reported every module here as a violation on its first run —
each one *documents* the rule in its docstring, and a docstring mentioning
QtWidgets is the opposite of a module importing it.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src" / "lwsm"

# A new core module is added here in the commit that creates it
# (`coding-overrides.md § O1`). `scanner.py` is the first to test that; `applog.py` was
# absent from this list while the criterion covered it, so the rule and its
# check disagreed and the check is the one that runs (LWSM-1006 § 4.7).
CORE_MODULES = [
    "actions.py",
    "appearance.py",
    "applog.py",
    "autostart.py",
    "boundedpath.py",
    "browsers.py",
    "configfile.py",
    "contrast.py",
    "controller.py",
    "foreign.py",
    "health.py",
    "language.py",
    "compose.py",
    "composewatch.py",
    "logbuffer.py",
    "maincollect.py",
    "mergetask.py",
    "message.py",
    "openlink.py",
    "placement.py",
    "service.py",
    "ports.py",
    "profile.py",
    "questiontext.py",
    "registry.py",
    "scanner.py",
    "scanroots.py",
    "settings.py",
    "sockdiag.py",
    "stores.py",
    "supervisor.py",
    "themefile.py",
    "trust.py",
    "update.py",
    "update_fetch.py",
    "update_key.py",
    "usage.py",
]

# The complement of core, named explicitly rather than derived from
# `coding-overrides.md § O1` as it was once worded: that was a two-way split excluding
# only the two UI modules, so anything deriving from it pulled in
# `__main__.py`, which imports QtWidgets **by design** — and would redden
# `test_core_never_imports_qtwidgets` on the day the derivation landed.
NON_CORE_MODULES = {
    "mainwindow.py",
    "projectrow.py",
    "controls.py",
    "actionsdialog.py",
    "startcommanddialog.py",
    "settingsdialog.py",
    "portlookup.py",
    "themedialog.py",
    "firstrun.py",
    "logpanel.py",
    "outline.py",
    "theme.py",
    "updatedialog.py",
    "tray.py",
    "__main__.py",
    "__init__.py",
}

# theme.py is the token DEFINITION site, so the palette's values necessarily
# live there. § O7's rule is about widget code, and this allowlist is explicit
# rather than the pattern happening to miss it.
COLOUR_EXEMPT = {"theme.py"}
# Every module that is not core, so a new one is covered as soon as it exists:
# `test_the_core_module_list_matches_the_criterion` makes it join one list.
WIDGET_MODULES = sorted(NON_CORE_MODULES - COLOUR_EXEMPT)

# Named constants are colours too: `Qt.GlobalColor.red` and
# `QColorConstants.Red` both pin a value the theme is supposed to own, and both
# sailed past the hex-and-QColor pattern (LWSM-1111). So is a colour named in a
# style sheet.
COLOUR_LITERAL = re.compile(
    r"#[0-9a-fA-F]{3,8}\b"
    r"|QColor\s*\("
    r"|Qt\.GlobalColor\.\w+"
    r"|QColorConstants\.[\w.]+"
    r"|\b(?:color|background)\s*:\s*(?!palette\b)[a-zA-Z]+\s*[;\"'}]"
)
PINNED_FONT = re.compile(r"QFont\s*\(\s*[\"']|\.setFamil(?:y|ies)\s*\(")


def strip_comments(source: str) -> str:
    """Source with comments removed and string literals untouched.

    This used to blank only lines whose first non-space character is `#`, so a
    **trailing** comment mentioning a hex value was reported as a colour
    literal — the check contradicting its own comment about comments
    (LWSM-1111). Splitting every line on `#` is not the fix either: it would
    cut a `#` inside a string. Tokenising is what tells the two apart.
    """
    lines = source.splitlines()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            row, column = token.start
            lines[row - 1] = lines[row - 1][:column]
    return "\n".join(lines)


def imported_names(path: Path) -> set[str]:
    """Every module name the file at `path` imports, at any nesting depth.

    Walks the tree rather than reading only top-level statements, so an import
    tucked inside a function or a `try` is caught too.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


@pytest.mark.parametrize("module", CORE_MODULES)
def test_core_never_imports_qtwidgets(module: str) -> None:
    offenders = {name for name in imported_names(SRC / module) if "QtWidgets" in name}
    assert not offenders, (
        f"{module} is a core module: a QtWidgets import is what makes it "
        f"need a display — found {sorted(offenders)}"
    )


def test_the_health_module_imports_no_qt_at_all() -> None:
    """INV-13 of LWSM-1034. Stricter than the core rule, as `ports.py` is: the
    request runs on a pool thread, and a `QObject` grown here to emit from would
    tie the one module that talks to a project's server to the event loop."""
    names = imported_names(SRC / "health.py")
    offenders = {name for name in names if "PySide6" in name}
    assert not offenders, f"health.py imports Qt: {sorted(offenders)}"


# LWSM-1548 INV-12. What reaches a network, by import.
NETWORK_IMPORTS = ("urllib", "http.client", "socket")
QT_NETWORK = "PySide6.QtNetwork"
# The single-instance socket, a file. `QAbstractSocket` is where Qt keeps the
# names of its errors. Everything else in `QtNetwork`, or the module whole,
# counts as reaching a network.
QT_LOCAL_SOCKET = {
    f"{QT_NETWORK}.{name}"
    for name in ("QAbstractSocket", "QLocalServer", "QLocalSocket")
}
# The one module that reaches the internet, the one that reaches a project's own
# server, on `localhost` or its unix socket, and the one that asks this
# machine's kernel for its sockets over netlink (LWSM-1020).
NETWORK_ALLOWED = {
    "update_fetch.py": {
        f"{QT_NETWORK}.{name}"
        for name in ("QNetworkAccessManager", "QNetworkReply", "QNetworkRequest")
    },
    "health.py": {"http.client", "socket"},
    "sockdiag.py": {"socket"},
}


def network_imports(path: Path) -> set[str]:
    """Which of `NETWORK_IMPORTS` the file at `path` imports, at any depth, and
    each name it takes from `QtNetwork` but the local socket's."""
    found: set[str] = set()
    # Without the bare module a `from` import names, which cannot tell
    # `from PySide6 import QtNetwork` from an import of the local socket.
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            found.update(w for w in NETWORK_IMPORTS if f"{name}.".startswith(f"{w}."))
            if f"{name}.".startswith(f"{QT_NETWORK}.") and name not in QT_LOCAL_SOCKET:
                found.add(name)
    return found


def test_only_update_fetch_reaches_the_internet() -> None:
    """LWSM-1548 INV-12: the download cannot move into `update.py` or a UI
    module without this naming it."""
    offenders = {
        path.relative_to(SRC).as_posix(): found
        for path in sorted(SRC.rglob("*.py"))
        if (
            found := network_imports(path)
            - NETWORK_ALLOWED.get(path.relative_to(SRC).as_posix(), set())
        )
    }
    assert not offenders, f"network imports outside update_fetch.py: {offenders}"


@pytest.mark.parametrize(
    ("statement", "seen"),
    [
        ("import urllib.request", {"urllib"}),
        ("from http import client", {"http.client"}),
        ("from PySide6 import QtNetwork", {QT_NETWORK}),
        ("import PySide6.QtNetwork as net", {QT_NETWORK}),
        ("from PySide6.QtNetwork import QTcpSocket", {f"{QT_NETWORK}.QTcpSocket"}),
        ("from PySide6.QtNetwork import QLocalSocket", set()),
    ],
)
def test_the_network_check_sees_a_planted_import(
    tmp_path: Path, statement: str, seen: set[str]
) -> None:
    """A scratch copy of another module with the import added."""
    planted = tmp_path / "settings.py"
    planted.write_text(
        (SRC / "settings.py").read_text(encoding="utf-8")
        + f"\n\ndef _fetch():\n    {statement}\n",
        encoding="utf-8",
    )
    assert network_imports(planted) == seen
    assert network_imports(SRC / "settings.py") == set()


def test_the_core_module_list_matches_the_criterion() -> None:
    """A source-invariant test (`testing-overrides.md § T10`): the list above is what
    actually enforces § O1, so a sixth core module that never reaches it is a
    `QtWidgets` import passing every gate — which is how `applog.py` came to be
    missing from it in the first place."""
    # Recursive, so a module in a subpackage is covered too; `glob` saw only
    # the top level (known-issue-033, LWSM-1324).
    on_disk = {path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py")}

    assert on_disk - NON_CORE_MODULES == set(CORE_MODULES)


def test_the_import_check_can_actually_fail(tmp_path: Path) -> None:
    """Guards the check itself.

    An AST walk that found nothing would pass every module silently, which is
    indistinguishable from a clean tree. This proves the detector fires.
    """
    offender = tmp_path / "offender.py"
    offender.write_text("from PySide6.QtWidgets import QLabel\n", encoding="utf-8")
    assert any("QtWidgets" in name for name in imported_names(offender))


@pytest.mark.parametrize("module", WIDGET_MODULES)
def test_no_colour_literals_in_widget_code(module: str) -> None:
    assert module not in COLOUR_EXEMPT
    source = (SRC / module).read_text(encoding="utf-8")
    # A hex value quoted in a comment explaining the rule is not a breach of it.
    found = COLOUR_LITERAL.findall(strip_comments(source))
    assert not found, f"{module} names a colour instead of a theme token: {found}"


@pytest.mark.parametrize(
    "snippet",
    [
        'self._pen = QColor("#ff0000")',
        "self._pen = QColor(255, 0, 0)",
        "painter.setPen(Qt.GlobalColor.red)",
        "painter.setPen(QColorConstants.Red)",
        'label.setStyleSheet("color: red")',
        'label.setStyleSheet("QLabel { background: white; }")',
    ],
    ids=["hex", "rgb", "globalcolor", "colorconstants", "sheet", "sheet-rule"],
)
def test_the_colour_check_can_actually_fail(snippet: str) -> None:
    """The two named-constant forms passed the detector unchallenged, so a
    widget could pin a colour and INV-8b would report green (LWSM-1111)."""
    assert COLOUR_LITERAL.search(strip_comments(snippet)), snippet


def test_a_hex_value_in_a_trailing_comment_is_not_a_breach() -> None:
    """The detector's own comment said comments are stripped; only whole-line
    ones were, so this line was reported as a colour literal (LWSM-1111)."""
    source = "width = 1  # the accent token is #2f6feb in the default palette\n"
    assert not COLOUR_LITERAL.search(strip_comments(source))


def test_a_hash_inside_a_string_is_not_mistaken_for_a_comment() -> None:
    """The other half of the same trade-off: splitting on `#` would truncate
    this line and hide a real breach behind it."""
    source = 'label.setText("#1")  # a caption\nself._pen = QColor("#ff0000")\n'
    assert COLOUR_LITERAL.search(strip_comments(source))


@pytest.mark.parametrize("module", WIDGET_MODULES)
def test_no_pinned_font_family_in_widget_code(module: str) -> None:
    source = (SRC / module).read_text(encoding="utf-8")
    assert not PINNED_FONT.search(source), (
        f"{module} pins a font family; § O7 says ask for the system font"
    )


@pytest.mark.parametrize(
    "snippet",
    ['QFont("Roboto")', 'font.setFamily("Roboto")', "font.setFamilies(names)"],
)
def test_the_font_check_can_actually_fail(snippet: str) -> None:
    assert PINNED_FONT.search(snippet), snippet


def test_the_exempt_module_is_the_one_that_holds_the_colours() -> None:
    # Guards the allowlist itself: if theme.py ever stops holding the palette,
    # the exemption is protecting nothing and should go. A value, not a `QColor`
    # call: `theme.py` also makes one from a token.
    source = strip_comments((SRC / "theme.py").read_text(encoding="utf-8"))
    assert re.search(r"[\"']#[0-9a-fA-F]{6}[\"']", source), (
        "theme.py is meant to be the colour site"
    )


def test_registry_never_imports_the_scanner() -> None:
    """LWSM-1007 § 4.1 — the dependency direction is `scanner` → `registry`.

    `scanner.py` imports `DECLARED_PORT_RANGE` and now `LauncherKind` from
    `registry.py`, so a runtime `from lwsm.scanner import ...` added here closes
    a cycle and **the package stops importing at all**, on both entry orders:

        python3 -c "import lwsm.registry"
          ImportError: cannot import name 'DECLARED_PORT_RANGE' from partially
          initialized module 'lwsm.registry'
        python3 -c "import lwsm.scanner"
          ImportError: cannot import name 'LauncherKind' from partially
          initialized module 'lwsm.scanner'

    An AST assertion rather than the obvious form — importing each module first
    in a fresh interpreter. That spawns a process, so it would carry the
    `integration` marker and be skipped by `local-ci.sh --fast`, which is the
    run a developer is most likely to be doing. This is in-process, is the
    invariant the cycle actually violates, and sits beside the other structural
    rules that are enforced by parsing rather than grepping.
    """
    assert "lwsm.scanner" not in imported_names(SRC / "registry.py")


def test_the_port_types_are_the_registrys() -> None:
    """LWSM-1385 INV-8 — one definition each, re-exported by the scanner. A
    second `PortRule` left in `scanner.py` would put findings into records
    that no longer equal themselves after a save and reload."""
    from lwsm import registry, scanner

    assert scanner.PortFinding is registry.PortFinding
    assert scanner.PortRule is registry.PortRule


def _is_translate_call(node: ast.AST) -> bool:
    """`QCoreApplication.translate(...)`, `self.tr(...)` or a bare `tr(...)`."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return name in {"translate", "tr"}


def translated_text_formatting(source: str) -> list[int]:
    """Lines where translated text reaches `str.format` or `%`.

    A translation is data from outside the program: one that drops or
    misspells a `{field}` makes `.format` raise inside a signal handler, the
    LWSM-1082 crash class (`port_text` carries the reasoning). The receiver
    counts as translated when it IS a translate call, or is a name last
    assigned one in the same function — the two shapes LWSM-1176 shipped.
    """
    hits: list[int] = []
    for scope in ast.walk(ast.parse(source)):
        if not isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef | ast.Module):
            continue
        translated: set[str] = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.Assign) and _is_translate_call(node.value):
                translated |= {t.id for t in node.targets if isinstance(t, ast.Name)}

        def is_translated(expr: ast.AST, names: set[str] = translated) -> bool:
            return _is_translate_call(expr) or (
                isinstance(expr, ast.Name) and expr.id in names
            )

        for node in ast.walk(scope):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"format", "format_map"}
                and is_translated(node.func.value)
            ) or (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Mod)
                and is_translated(node.left)
            ):
                hits.append(node.lineno)
    return sorted(set(hits))


def test_translated_text_is_never_passed_to_str_format() -> None:
    """LWSM-1193 — the rule `mainwindow.py` stated three times, enforced once.

    It was broken twice and caught twice by reading (LWSM-1176). Substitute
    Qt's `%1` with `str.replace`, which cannot raise whatever a translation
    returns.
    """
    offenders = {
        path.relative_to(SRC).as_posix(): lines
        for path in sorted(SRC.rglob("*.py"))
        if (lines := translated_text_formatting(path.read_text(encoding="utf-8")))
    }
    assert not offenders, f"translated text formatted with str.format or %: {offenders}"


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ('QCoreApplication.translate("C", "port {p}").format(p=1)', True),
        ('def f():\n    text = self.tr("n {0}")\n    return text.format(1)', True),
        ('translate("C", "%s ports") % 3', True),
        ('QCoreApplication.translate("C", "port %1").replace("%1", "1")', False),
        ('"plain {0}".format(1)', False),
    ],
    ids=["direct", "via-name", "percent", "replace-is-fine", "untranslated"],
)
def test_the_translated_formatting_check_sees_each_shape(
    source: str, caught: bool
) -> None:
    """The check itself, so a green run above means something."""
    assert bool(translated_text_formatting(source)) is caught


QT_FIXTURES = {"qtbot", "qapp", "app_font"}


def test_every_test_needing_a_qt_application_carries_the_gui_marker() -> None:
    """`testing-overrides.md § T6`: a test that needs a Qt application object carries
    the
    `gui` marker, set on the test or by the module's `pytestmark`.

    Nothing selects on the marker; it says which tests need Qt. Ten carried no
    marker when this was written, so the label had stopped meaning that
    (LWSM-1330).
    """
    tests_dir = SRC.parent.parent / "tests"
    unmarked = []
    for path in sorted(tests_dir.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        module_marked = any(
            isinstance(node, ast.Assign)
            and any(getattr(t, "id", "") == "pytestmark" for t in node.targets)
            and "gui" in ast.unparse(node.value)
            for node in tree.body
        )
        for node in tree.body:
            if not (
                isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
            ):
                continue
            if not QT_FIXTURES & {arg.arg for arg in node.args.args}:
                continue
            marked = module_marked or any(
                "mark.gui" in ast.unparse(d) for d in node.decorator_list
            )
            if not marked:
                unmarked.append(f"{path.name}::{node.name}")
    assert unmarked == [], "tests using a Qt fixture with no `gui` marker:\n" + (
        "\n".join(unmarked)
    )


def test_no_test_undoes_its_monkeypatch() -> None:
    """A test's `monkeypatch` is the one `conftest.py`'s fixtures patch with, so
    `undo()` also removes what keeps the test off the user's own settings folder,
    runtime folder and systemd. One test then started a server without them
    (LWSM-1703). `with monkeypatch.context()` ends the test's own patches alone.
    """
    tests_dir = SRC.parent.parent / "tests"
    undone = [
        f"{path.name}:{node.lineno}"
        for path in sorted(tests_dir.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "undo"
    ]
    assert undone == [], "use `with monkeypatch.context()` instead"


def test_every_test_file_that_runs_git_is_kept_off_the_users_own() -> None:
    """Git otherwise reads the user's settings, which can sign a scratch commit
    with their key or run their hooks on it, and an inherited `GIT_DIR` turns it
    on their repository (LWSM-1709)."""
    tests_dir = SRC.parent.parent / "tests"
    unguarded = [
        path.name
        for path in sorted(tests_dir.glob("test_*.py"))
        if re.search(r"[\"']git[\"']", source := path.read_text(encoding="utf-8"))
        and '"scratch_machine"' not in source
    ]
    assert unguarded == [], "add `usefixtures` of `scratch_machine` to `pytestmark`"


# Their own `wheelEvent` changes the value; `controls.py`'s versions pass the
# wheel on (LWSM-1637).
WHEEL_CHANGES_IT = {
    "QComboBox",
    "QFontComboBox",
    "QSpinBox",
    "QDoubleSpinBox",
    "QDateEdit",
    "QTimeEdit",
    "QDateTimeEdit",
    "QSlider",
    "QDial",
    "QTabBar",
    "QTabWidget",
}


def wheel_changed_controls(source: str) -> set[str]:
    """The Qt controls in `WHEEL_CHANGES_IT` this source builds or subclasses."""
    used: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        names: list[ast.expr] = []
        if isinstance(node, ast.Call):
            names = [node.func]
        elif isinstance(node, ast.ClassDef):
            names = node.bases
        for name in names:
            text = name.attr if isinstance(name, ast.Attribute) else None
            text = name.id if isinstance(name, ast.Name) else text
            if text in WHEEL_CHANGES_IT:
                used.add(text)
    return used


def test_no_control_changes_its_value_on_the_wheel() -> None:
    """LWSM-1637: scrolling the project list with the pointer over a row's
    browser box changed that project's browser and saved it."""
    found = {
        path.relative_to(SRC).as_posix(): used
        for path in sorted(SRC.rglob("*.py"))
        if path.name != "controls.py"
        and (used := wheel_changed_controls(path.read_text(encoding="utf-8")))
    }

    assert not found, f"use controls.py's versions instead: {found}"


def test_the_wheel_check_sees_each_shape() -> None:
    assert wheel_changed_controls("class A(QtWidgets.QComboBox): pass") == {"QComboBox"}
    assert wheel_changed_controls("box = QSpinBox()") == {"QSpinBox"}
    assert not wheel_changed_controls("isinstance(box, QComboBox)")
