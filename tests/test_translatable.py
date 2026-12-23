"""The strings this app promises a translator are ones the extractor can see.

`QCoreApplication.translate()` calls are only worth anything if `lupdate` can
find them, and nothing else in the gate asks whether it can — ruff, the type
checker and every runtime test pass on a call the extractor silently ignores.
Written after `pyside6-lupdate` reported "Found 0 source text(s)" for a module
holding dozens of them (LWSM-1304).

The extractor is PySide6's own, so it is present wherever the app's runtime
dependency is, CI included — and it is the same tool a translator would run.
"""

from __future__ import annotations

import ast
import re
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterator
from pathlib import Path

import pytest

import pseudo_translation

REPO = Path(__file__).resolve().parents[1]
SOURCES = sorted((REPO / "src" / "lwsm").glob("*.py"))
# `shown()` translates a template held in a variable, on purpose: each one is
# marked where it is written (LWSM-1478).
DRAWS_A_VARIABLE = REPO / "src" / "lwsm" / "message.py"


@pytest.fixture(scope="module")
def extracted(tmp_path_factory) -> dict[str, set[str]]:
    """Every source string lupdate finds, keyed by the context it found it in."""
    out = tmp_path_factory.mktemp("ts") / "lwsm.ts"
    done = subprocess.run(
        [
            "pyside6-lupdate",
            "-tr-function-alias",
            "translate+=counted",
            *[str(p) for p in SOURCES],
            "-ts",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr or done.stdout
    assert out.exists(), done.stdout

    found: dict[str, set[str]] = {}

    # and this file was generated seconds ago by lupdate from this repo's own
    # sources into a tmp directory. Adding `defusedxml` as a dependency to read
    # our own output would be the larger change.
    for context in ET.parse(out).getroot().iter("context"):  # noqa: S314
        name = context.findtext("name") or ""
        for message in context.iter("message"):
            found.setdefault(name, set()).add(message.findtext("source") or "")
    return found


def test_the_extractor_finds_strings_at_all(extracted) -> None:
    """The one that was false (LWSM-1304).

    A variable as the CONTEXT argument makes lupdate skip the call entirely —
    measured against a probe where the only difference was a literal. So every
    translate() call in these modules was invisible, and no other check noticed
    because they all pass on a call nobody can extract.
    """
    assert extracted, "pyside6-lupdate found no translatable string in any module"


def test_each_module_uses_exactly_one_context(extracted) -> None:
    """§ 4.4's one-context-per-file rule, asked of the EXTRACTOR.

    `test_every_translated_string_uses_one_context` in test_mainwindow.py asks
    it of a running window, so it can only see strings that window happens to
    produce — a stray context on a rescan-only message survived it. lupdate
    reads every call in the file whether or not anything runs it.

    It is also what now holds the rule the `_TR_CONTEXT` constant used to hold
    by construction (LWSM-1304).
    """
    assert set(extracted) == {
        "ProjectRow",
        "SettingsDialog",
        "FirstRunDialog",
        "PortLookupDialog",
        "LogPanel",
        "UpdateDialog",
        "ActionsDialog",
        "StartCommandDialog",
        "QuestionDialog",
        # The entry point's own sentences, and the core modules' (LWSM-1478).
        "Startup",
        "Core",
    }, sorted(extracted)


def _translate_calls(path: Path) -> list[ast.Call]:
    """Every `QCoreApplication.translate(...)` call in `path`."""
    return [
        node
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "translate"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "QCoreApplication"
    ]


def test_the_walk_sees_a_planted_offence(tmp_path: Path) -> None:
    """The guard below reports nothing on a clean tree, and on a broken walk.

    `_translate_calls` matches one spelling — an attribute named `translate` on
    a bare `QCoreApplication`. A refactor to `QtCore.QCoreApplication.translate`
    or a wrapper, or an `ast.parse` that raises, makes it match nothing, and a
    check that finds no offenders is exactly what a clean tree looks like. So
    the walk is asked to find one that is definitely there.

    Contributed by the finbreak session, 2026-09-21, which hit this class
    independently and had the leg this file was missing. It also measured the
    shape checked here as one of four rather than three: a call routed through
    a helper extracts nothing while reading as a literal at every call site.
    That shape is absent here — no function in `src/lwsm/` passes a parameter
    to `translate()` — so this file does not test for it. Add the case with the
    wrapper, not before it.
    """
    planted = tmp_path / "planted.py"
    planted.write_text(
        "from PySide6.QtCore import QCoreApplication\n"
        "\n"
        "def f(source: str) -> str:\n"
        '    return QCoreApplication.translate("Ctx", source)\n',
        encoding="utf-8",
    )

    calls = _translate_calls(planted)
    assert len(calls) == 1, f"the walk found no translate() call to judge: {calls}"

    offenders = [
        index for index in (0, 1) if not isinstance(calls[0].args[index], ast.Constant)
    ]
    assert offenders == [1], (
        "the walk must flag a non-literal source argument; it reported "
        f"{offenders} for a call whose source is a parameter"
    )


def _offences(call: ast.Call) -> list[str]:
    """Why lupdate would skip `call`, or an empty list if it would not.

    The single place the rule lives, so the probes below measure the guard
    rather than a copy of it that can drift away from the guard.

    Two offences, and the second is not a special case of the first. A
    non-literal argument is the shape the review found. Too FEW positional
    arguments is the shape a keyword call takes — `translate("Ctx",
    sourceText=...)` presents an empty positional list, so an index-based
    check examines nothing and reports clean. It is an offence even when the
    keyword's value is a literal, because lupdate reads position, not name.
    """
    offences = [
        f"argument {index} is not a literal: {ast.unparse(call.args[index])}"
        for index in (0, 1)
        if len(call.args) > index and not isinstance(call.args[index], ast.Constant)
    ]
    if len(call.args) < 2:
        offences.append(
            f"only {len(call.args)} positional argument(s); lupdate reads "
            f"position, so a keyword argument is invisible to it"
        )
    return offences


# Call shapes lupdate cannot read, each of which must reach an offender list.
# A keyword argument is the one that reads as innocent: `sourceText="hello"` is
# a literal, and lupdate still extracts nothing, so accepting it because the
# value is a literal would encode a false allowance. Contributed by the
# finbreak session, 2026-09-21, which measured its own walk skipping all three
# — it bound-checked the positional list and never read `node.keywords`, so a
# keyword call was not examined at all.
INVISIBLE_SHAPES = [
    'QCoreApplication.translate("Ctx", var)',
    'QCoreApplication.translate("Ctx", sourceText=var)',
    "QCoreApplication.translate(context=CTX, sourceText=var)",
    'QCoreApplication.translate("Ctx", sourceText="hello")',
]


@pytest.mark.parametrize("expression", INVISIBLE_SHAPES)
def test_an_unextractable_shape_reaches_an_offender_list(
    tmp_path: Path, expression: str
) -> None:
    """Arity is its own offender, so a keyword call cannot pass quietly.

    The literal check indexes the positional arguments. A call that passes
    them by keyword has an empty positional list, so every index is skipped
    and a walk that only checks literals examines nothing — which is why the
    arity assertion is a separate list rather than a `continue`. Deleting it
    lets the last three of these through.
    """
    probe = tmp_path / "probe.py"
    probe.write_text(f"def f(var, CTX):\n    return {expression}\n", encoding="utf-8")

    calls = _translate_calls(probe)
    assert len(calls) == 1, f"the walk did not find the call to judge: {calls}"

    assert _offences(calls[0]), (
        f"lupdate extracts nothing from {expression!r}, and the guard raised "
        f"no offence against it"
    )


def test_a_clean_call_raises_nothing(tmp_path: Path) -> None:
    """The reverse of the case above, or the guard could pass by always failing.

    Four shapes that must be caught prove nothing on their own — a check
    hard-coded to object satisfies every one of them. This is the case that
    must come back empty.
    """
    probe = tmp_path / "clean.py"
    probe.write_text(
        'def f():\n    return QCoreApplication.translate("Ctx", "hello")\n',
        encoding="utf-8",
    )

    calls = _translate_calls(probe)
    assert len(calls) == 1
    assert _offences(calls[0]) == []


# Every fragment LWSM-1252 and LWSM-1258 recovered, with the context it belongs
# to. Named here rather than counted, so a fragment that stops being extracted
# fails under its own id instead of moving a total.
RECOVERED = [
    ("ProjectRow", "%1 new"),
    ("ProjectRow", "%1 changed"),
    ("ProjectRow", "%1 port no longer detected"),
    ("ProjectRow", "%1 override differs"),
    ("ProjectRow", "%1 duplicate"),
    ("ProjectRow", "%1 missing"),
    ("ProjectRow", "%1 is hidden"),
    ("ProjectRow", "%1 is shown again"),
    ("ProjectRow", "Start %1"),
    ("ProjectRow", "Stop %1"),
    ("ProjectRow", "Restart %1"),
    ("ProjectRow", "Open %1 in a browser"),
]


@pytest.mark.parametrize(("context", "source"), RECOVERED, ids=lambda v: v)
def test_a_recovered_fragment_is_extractable(extracted, context, source) -> None:
    """The strings LWSM-1252 and LWSM-1258 made visible to a translator.

    Asked of the EXTRACTOR, not of the AST, because that is the property the
    user gets: `test_every_translate_call_passes_literals_for_context_and_source`
    below holds the shape, and this holds the outcome. Both are wanted — a
    future call could satisfy the shape and still be dropped for a reason
    neither of us has met yet.

    Split across three defects that read as one: a loop variable in
    `_merge_parts` and again in the accessible-name loop (LWSM-1252), and a
    conditional inside the call in `set_project_hidden` (LWSM-1258).
    """
    assert source in extracted.get(context, set()), (
        f"lupdate did not extract {source!r} under {context!r}; "
        f"it is a user-visible string no translator can reach"
    )


@pytest.mark.parametrize(
    "path", [p for p in SOURCES if p != DRAWS_A_VARIABLE], ids=lambda p: p.name
)
def test_every_translate_call_passes_literals_for_context_and_source(
    path: Path,
) -> None:
    """One regressed call site is invisible to the tests above (LWSM-1304).

    They ask whether extraction works at all and which contexts came back —
    neither notices one string going missing, which a mutant routing a single
    call through a variable confirmed. Parsed rather than grepped, for
    `test_layering.py`'s reason: the property is what the argument IS, and a
    substring search cannot tell a literal from a name.

    **Both arguments, since LWSM-1252/1258 closed the class.** The context
    argument was the whole check while `_TR_CONTEXT` was the only known way to
    lose a string. The source argument fails identically and did, three times
    in one file — twice through a loop variable and once through a conditional
    written inside the call. Checking one and not the other left half the
    defect uncovered, and no linter reports either.
    """
    offenders = [
        (node.lineno, offence)
        for node in _translate_calls(path)
        for offence in _offences(node)
    ]

    assert not offenders, (
        f"{path.name}: lupdate would skip these calls, so their strings are "
        f"not extractable and no translator can reach them: {offenders}"
    )


# --- LWSM-1478: the core modules' `Message`s --------------------------------


def _called(node: ast.AST) -> str:
    """The last part of the name `node` calls, or "" for anything else."""
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _is_marked(node: ast.AST) -> bool:
    """Whether `node` is `QT_TRANSLATE_NOOP("Core", <literal>)`, or
    `counted("Core", <literal>, None, <number>)`, all by position."""
    return (
        isinstance(node, ast.Call)
        and (_called(node), len(node.args))
        in (("QT_TRANSLATE_NOOP", 2), ("counted", 4))
        and all(
            isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            for arg in node.args[:2]
        )
        and ast.literal_eval(node.args[0]) == "Core"
    )


def _is_glued(node: ast.AST) -> bool:
    """Whether `node` builds a plain `str` out of parts, on either branch."""
    if isinstance(node, ast.IfExp):
        return _is_glued(node.body) or _is_glued(node.orelse)
    return isinstance(node, ast.JoinedStr) or (
        isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod))
    )


# Templates marked where they are chosen or named, then handed on. The names are
# exact, so any other variable is still an offence.
HANDED_ON = {
    "compose.py": {"missing"},
    "configfile.py": {"self._tail"},
    "scanner.py": {"MINOR_TAIL"},
    "settings.py": {"not_whole"},
}


def _message_offences(
    source: str, handed_on: Collection[str] = frozenset()
) -> list[str]:
    """Each place in `source` that would lose a core sentence's translation."""
    offences = []
    for node in ast.walk(ast.parse(source)):
        if _called(node) == "Message":
            assert isinstance(node, ast.Call)
            if not node.args or not (
                _is_marked(node.args[0]) or ast.unparse(node.args[0]) in handed_on
            ):
                offences.append(f"{node.lineno}: a template lupdate cannot see")
        if (
            _called(node) == "BoundedReasons"
            and not _is_marked(node.args[1])
            and ast.unparse(node.args[1]) not in handed_on
        ):
            offences.append(f"{node.lineno}: a tail lupdate cannot see")
        if isinstance(node, ast.JoinedStr) and any(
            _called(part) in ("translate", "QT_TRANSLATE_NOOP", "Message")
            for part in ast.walk(node)
        ):
            offences.append(f"{node.lineno}: a translation inside an f-string")
        if (
            isinstance(node, ast.Call)
            and ast.unparse(node.func).endswith("action_failed.emit")
            and any(_is_glued(arg) for arg in node.args)
        ):
            offences.append(f"{node.lineno}: a glued sentence sent to the window")
    return offences


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_every_core_sentence_keeps_its_translation(path: Path) -> None:
    """LWSM-1478. Nothing fails at run time when one does not: the user just
    reads English."""
    source = path.read_text(encoding="utf-8")
    assert _message_offences(source, HANDED_ON.get(path.name, ())) == []


MARKED = 'QT_TRANSLATE_NOOP("Core", "no %1")'


@pytest.mark.parametrize(
    "expression",
    [
        'Message("no %1", x)',
        "Message(template, x)",
        "Message()",
        'Message(f"no {x}")',
        'Message(QT_TRANSLATE_NOOP("Other", "no %1"), x)',
        'Message(QT_TRANSLATE_NOOP("Core", template), x)',
        'Message(QT_TRANSLATE_NOOP("Core", "a" if x else "b"))',
        'Message(QT_TRANSLATE_NOOP("Core", f"no {x}"))',
        'Message(counted("Core", template, None, x), x)',
        'Message(counted("Core", "no %1", None, count=x), x)',
        "message.Message(template, x)",
        'BoundedReasons(9, "and %1 more")',
        'f\'{QCoreApplication.translate("Ctx", "no")} {x}\'',
        f"f'{{x}}: {{{MARKED}}}'",
        f"f'{{x}}: {{Message({MARKED}, x)}}'",
        'self.action_failed.emit(path, f"no {x}")',
        'self.action_failed.emit(path, "no " + x)',
        'controller.action_failed.emit(path, "no %s" % x)',
        'self.action_failed.emit(path, y if x else f"no {x}")',
    ],
)
def test_the_message_guard_sees_a_planted_offence(expression: str) -> None:
    assert _message_offences(f"def f(self, x):\n    {expression}\n")


@pytest.mark.parametrize(
    "expression",
    [
        f"Message({MARKED}, x)",
        f'Message({MARKED}, f"{{x}}")',
        'Message(QT_TRANSLATE_NOOP("Core", "no " "%1"), x)',
        'Message(counted("Core", "no %1", None, x), x)',
        f"self.action_failed.emit(path, Message({MARKED}, x + y))",
        'log.info(f"no {x}")',
    ],
)
def test_the_message_guard_passes_a_marked_one(expression: str) -> None:
    assert _message_offences(f"def f(self, x):\n    {expression}\n") == []


def test_a_template_handed_on_is_allowed_by_its_exact_name() -> None:
    source = "Message(chosen, x)\nMessage(other, x)\n"
    assert _message_offences(source, {"chosen"}) == ["2: a template lupdate cannot see"]


# What a core sentence counts, straight after the number: "%2 more problem(s)",
# "%3 Go files". The nouns are named, because "%1 runs in Docker" ends in s too.
_COUNTS = re.compile(
    r"%\d+ (?:more )?(?:\w+ )?"
    r"(?:bytes|characters|deep|entries|files|folders|hops|lines|minutes|notes"
    r"|problems|processes|projects|records|rows|seconds|servers|strings)\b"
    r"|(?<!http)\(e?s\)"
)
# A value that is a count wherever it is used, whatever the sentence calls it.
_A_COUNT = re.compile(r"\blen\(|\b(?:MAX_\w+|\w+_(?:TIMEOUT|SECONDS))\b")


def _uncounted(source: str) -> list[str]:
    """Each core sentence in `source` with a number and no plural forms."""
    offences = []
    for node in ast.walk(ast.parse(source)):
        if _called(node) == "QT_TRANSLATE_NOOP":
            assert isinstance(node, ast.Call)
            template = ast.literal_eval(node.args[1])
            if _COUNTS.search(template):
                offences.append(f"{node.lineno}: {template}")
        elif (
            _called(node) == "Message"
            and isinstance(node, ast.Call)
            and node.args
            and _called(node.args[0]) == "QT_TRANSLATE_NOOP"
        ):
            offences += [
                f"{node.lineno}: {ast.unparse(value)}"
                for value in node.args[1:]
                if _A_COUNT.search(ast.unparse(value))
            ]
    return offences


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_every_core_sentence_that_counts_has_plural_forms(path: Path) -> None:
    """LWSM-1651. A limit that is never 1 too: Polish words 5 and 1000 apart from
    2, and nothing but the missing forms shows that a translator was not asked."""
    assert _uncounted(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "expression",
    [
        'Message(QT_TRANSLATE_NOOP("Core", "over %1 bytes"), limit)',
        'Message(QT_TRANSLATE_NOOP("Core", "%1: only %2 Go files"), x, y)',
        'Message(QT_TRANSLATE_NOOP("Core", "process(es) %1 left"), x)',
        'QT_TRANSLATE_NOOP("Core", "and %1 more problems, not shown")',
        'Message(QT_TRANSLATE_NOOP("Core", "holds %1 widgets"), len(x))',
        'Message(QT_TRANSLATE_NOOP("Core", "at most %1 widgets"), limits.MAX_X)',
        'Message(QT_TRANSLATE_NOOP("Core", "after %1 beats"), f"{X_SECONDS:g}")',
    ],
)
def test_the_plural_guard_sees_a_planted_offence(expression: str) -> None:
    assert _uncounted(f"def f(x):\n    {expression}\n")


@pytest.mark.parametrize(
    "expression",
    [
        'Message(counted("Core", "over %1 bytes", None, MAX_X), MAX_X)',
        'Message(QT_TRANSLATE_NOOP("Core", "%1 runs in Docker"), x)',
        'Message(QT_TRANSLATE_NOOP("Core", "%1 is not a whole number of pixels"), x)',
        'Message(QT_TRANSLATE_NOOP("Core", "port %1 is not an integer %2-%3"), x, 1)',
        "Message(chosen, MAX_X)",
    ],
)
def test_the_plural_guard_passes_a_sentence_that_counts_nothing(expression) -> None:
    assert _uncounted(f"def f(x):\n    {expression}\n") == []


def test_every_core_template_is_extracted(extracted) -> None:
    """The extractor's own answer, for what the guard above reads off the source."""
    written = {
        ast.literal_eval(node.args[1])
        for path in SOURCES
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _is_marked(node)
    }
    assert "%1; %2" in written, "the walk found no template in message.py"
    assert written == extracted["Core"]


def _flattened(source: str) -> list[str]:
    """Each `str()` of a caught exception that is not in a log call."""
    tree = ast.parse(source)
    logged = {
        id(part)
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and ast.unparse(call.func).startswith("log.")
        for part in ast.walk(call)
    }
    return [
        f"{node.lineno}: {ast.unparse(node)}"
        for handler in ast.walk(tree)
        if isinstance(handler, ast.ExceptHandler) and handler.name
        for node in ast.walk(handler)
        if isinstance(node, ast.Call)
        and id(node) not in logged
        and ast.unparse(node) == f"str({handler.name})"
    ]


@pytest.mark.parametrize(
    "name", ["controller.py", "mainwindow.py", "projectrow.py", "__main__.py"]
)
def test_an_exception_s_text_is_taken_with_why(name: str) -> None:
    """`str(exc)` gives English even where `exc` was raised with a `Message`."""
    source = (REPO / "src" / "lwsm" / name).read_text(encoding="utf-8")
    assert _flattened(source) == []


def test_the_exception_guard_sees_a_planted_offence() -> None:
    planted = (
        "try:\n    pass\nexcept OSError as exc:\n"
        "    log.info('%s', str(exc))\n    show(str(exc))\n"
    )
    assert _flattened(planted) == ["5: str(exc)"]


# --- LWSM-1554: what a translator is given, from `scripts/translations.sh` ----


@pytest.fixture(scope="module")
def for_a_translator(tmp_path_factory) -> list[ET.Element]:
    """Each message of the file the script starts a new language with."""
    path = pseudo_translation.sources(tmp_path_factory.mktemp("tree"))
    return list(ET.parse(path).getroot().iter("message"))  # noqa: S314


@pytest.mark.parametrize(
    "source",
    [
        "%1 projects running",
        "%1 (+%2 more)",
        "Listed %1 of %2 projects",
        "%1 project(s) past the first %2 were not loaded",
        "%1 stopped, but %2 process(es) could not be signalled: %3",
        "and %1 more problem(s), not shown",
        "Docker did not answer within %1 seconds",
        "too large: over %1 bytes",
        "process(es) %1 could not be signalled",
    ],
)
def test_a_sentence_with_a_number_has_a_wording_for_each_plural_form(
    for_a_translator, source
) -> None:
    """German has two. Dies too on the script no longer naming `counted`."""
    (message,) = [m for m in for_a_translator if m.findtext("source") == source]
    assert len(message.findall("translation/numerusform")) == 2


# Each is only part of a sentence, which its own words do not say.
FRAGMENTS = [
    "is not an object holding exactly port, rule and source",
    "port %1 is not an integer %2-%3",
    "rule %1 is not a known rule",
    "source %1 is not text of 1-%2 characters",
    "names port %1, not the stored port",
    "%1: port_from %2",
    "%1: port_conflicts entry %2",
]


@pytest.mark.parametrize("source", FRAGMENTS)
def test_a_part_of_a_sentence_comes_with_a_note_that_says_so(
    for_a_translator, source
) -> None:
    (message,) = [m for m in for_a_translator if m.findtext("source") == source]
    assert "project" in (message.findtext("extracomment") or "")


# --- LWSM-1652: what stays on screen is worded again -------------------------

# What shows its argument in the message strip or on a row, or adds it to what does.
_SHOWS = {
    *("set_status_message", "start_rescan", "together", "_apply_merge"),
    *("_finish_rescan", "_holder_appeared_while_deciding", "_refuse_import"),
    *("_report_failure", "_save_setting", "_switch_theme", "_write_records"),
}


def _outside_lambdas(node: ast.AST) -> Iterator[ast.AST]:
    """`node` and what is under it, less what a `lambda` puts off."""
    if not isinstance(node, ast.Lambda):
        yield node
        for child in ast.iter_child_nodes(node):
            yield from _outside_lambdas(child)


def _worded_once(source: str) -> list[str]:
    """Each sentence that is shown in the language of the moment for good."""
    tree = ast.parse(source)
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    offences = set()

    def look(node: ast.AST) -> None:
        offences.update(
            f"{part.lineno}: {ast.unparse(part)}"
            for part in _outside_lambdas(node)
            if isinstance(part, ast.Call) and _called(part) == "translate"
        )

    makers = set()
    for function in functions:
        shown = [
            argument
            for call in ast.walk(function)
            if isinstance(call, ast.Call) and _called(call) in _SHOWS
            for argument in (*call.args, *(word.value for word in call.keywords))
        ]
        names = set()
        for argument in shown:
            look(argument)
            for part in ast.walk(argument):
                if isinstance(part, ast.Name):
                    names.add(part.id)
            makers |= {_called(part) for part in _outside_lambdas(argument)}
        for node in ast.walk(function):
            if isinstance(node, ast.Assign | ast.AugAssign):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                if any(isinstance(t, ast.Name) and t.id in names for t in targets):
                    look(node.value)
                    makers |= {_called(part) for part in _outside_lambdas(node.value)}
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in names
            ):
                look(node)
    # The functions that make one of those, by what they return.
    for function in functions:
        if function.name in makers:
            for node in ast.walk(function):
                if isinstance(node, ast.Return) and node.value is not None:
                    look(node.value)
    return sorted(offences)


@pytest.mark.parametrize("name", ["mainwindow.py", "__main__.py"])
def test_a_sentence_left_on_screen_is_worded_again(name: str) -> None:
    """Put each in `Worded`, or hand `set_status_message` a function."""
    assert (
        _worded_once((REPO / "src" / "lwsm" / name).read_text(encoding="utf-8")) == []
    )


SENTENCE = 'QCoreApplication.translate("ProjectRow", "%1 started")'


@pytest.mark.parametrize(
    "body",
    [
        f"self.set_status_message({SENTENCE})",
        f'self.set_status_message({SENTENCE}.replace("%1", name))',
        f"said = {SENTENCE}\n    self.set_status_message(said)",
        f"said = {SENTENCE}\n    self.set_status_message(lambda: _shown(said))",
        f"said += {SENTENCE}\n    self._finish_rescan(said)",
        f"parts.append({SENTENCE})\n    return together(*parts)",
        f"self.set_status_message(self.f(x))\n    return {SENTENCE}",
        f"said = self.f(x)\n    self._report_failure(p, said)\n    return {SENTENCE}",
    ],
)
def test_the_wording_guard_sees_a_planted_offence(body: str) -> None:
    assert _worded_once(f"def f(self, x):\n    {body}\n")


@pytest.mark.parametrize(
    "body",
    [
        f"self.set_status_message(lambda: {SENTENCE})",
        f"said = Worded(lambda: {SENTENCE})\n    self.set_status_message(said)",
        "self.set_status_message(lambda: f(x))\n    return " + SENTENCE,
        f"title = {SENTENCE}\n    box.setWindowTitle(title)",
    ],
)
def test_the_wording_guard_passes_a_sentence_said_again(body: str) -> None:
    assert _worded_once(f"def f(self, x):\n    {body}\n") == []
