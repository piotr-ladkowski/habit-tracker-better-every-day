"""WCAG 2.2 AA contrast, computed from the real CSS custom properties (light, dark, every accent)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).parent.parent / "app" / "static" / "app.css").read_text()
ACCENTS = ["blue", "teal", "orange", "violet", "rose", "olive"]


def block(selector_re: str) -> dict[str, str]:
    m = re.search(selector_re + r"\s*\{([^}]*)\}", CSS, re.M)
    assert m, selector_re
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", m.group(1)))


def palette(theme: str, accent: str) -> dict[str, str]:
    if theme == "light":
        p = block(r"^:root")
        if accent != "blue":
            p.update(block(rf':root\[data-accent="{accent}"\]'))
    else:
        p = {**block(r"^:root"), **block(r':root\[data-theme="dark"\]')}
        if accent != "blue":
            p.update(block(rf':root\[data-theme="dark"\]\[data-accent="{accent}"\]'))
    return p


def lum(hex_: str) -> float:
    h = hex_.strip().lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a: str, b: str) -> float:
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


TEXT_PAIRS = [
    ("--text", "--bg"),
    ("--text", "--surface"),
    ("--text", "--surface-2"),
    ("--muted", "--bg"),
    ("--muted", "--surface"),
    ("--muted", "--surface-2"),
    ("--accent", "--bg"),
    ("--accent", "--surface"),
    ("--accent", "--surface-2"),
    ("--on-accent", "--accent"),
    ("--ok", "--surface"),
    ("--ok", "--bg"),
    ("--ok", "--ok-bg"),
    ("--warn", "--surface"),
    ("--warn", "--warn-bg"),
    ("--bad", "--surface"),
    ("--bad", "--bg"),
    ("--bad", "--bad-bg"),
    ("--info", "--surface"),
    ("--info", "--bg"),
]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("accent", ACCENTS)
def test_text_meets_aa_4_5_to_1(theme, accent):
    p = palette(theme, accent)
    failures = [
        (fg, bg, round(ratio(p[fg], p[bg]), 2))
        for fg, bg in TEXT_PAIRS
        if ratio(p[fg], p[bg]) < 4.5
    ]
    assert not failures, failures


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("accent", ACCENTS)
def test_focus_ring_and_form_borders_meet_3_to_1(theme, accent):
    p = palette(theme, accent)
    assert ratio(p["--accent"], p["--bg"]) >= 3 and ratio(p["--accent"], p["--surface"]) >= 3
    control = p.get("--control-border", p["--border-strong"])
    assert ratio(control, p["--surface"]) >= 3, (control, round(ratio(control, p["--surface"]), 2))
    assert ratio(control, p["--bg"]) >= 3
