"""Theme files for the LWSM-1630 tests. Not named `test_*`, so pytest imports it."""

from __future__ import annotations

import json
from pathlib import Path

from lwsm.themefile import TOKENS, ThemeFile, parse_theme


def harbour(**changes: object) -> dict:
    """The spec's own example (§ 4.1), a readable dark theme, with `changes`."""
    return {
        "schema_version": 1,
        "name": "Harbour",
        "is_dark": True,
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
            "state_unknown": "#d2ae2d",
        },
    } | changes


def recoloured(**colours: object) -> dict:
    """`harbour` with some colours replaced or added."""
    document = harbour()
    document["colours"] |= colours
    return document


def fog(name: str = "Fog") -> dict:
    """The least readable theme there is: every colour the same."""
    return harbour(name=name, colours=dict.fromkeys(TOKENS, "#808080"))


def theme_of(document: dict) -> ThemeFile:
    return parse_theme(document)[0]


def write_json(path: Path, document: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path
