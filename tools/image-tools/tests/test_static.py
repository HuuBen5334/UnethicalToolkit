"""The page's design tokens are a contract: colours and lengths live only in the :root
token blocks of app.css, so components can't drift into one-off values. Media query
conditions are exempt (CSS can't use variables there)."""
from __future__ import annotations

import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.css").read_text()
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
LENGTH = re.compile(r"(?<![\w.-])\d*\.?\d+(px|rem|em|ch|vh|vw)\b")


def _outside_tokens(css: str) -> list[tuple[int, str]]:
    """Lines of declarations that aren't inside a `:root { ... }` block."""
    css = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), css, flags=re.S)
    out, depth, root_depth = [], 0, None
    for n, line in enumerate(css.splitlines(), 1):
        stripped = line.strip()
        if root_depth is None and stripped.startswith(":root") and "{" in stripped:
            root_depth = depth
        elif root_depth is None and not stripped.startswith("@media"):
            out.append((n, line))
        depth += line.count("{") - line.count("}")
        if root_depth is not None and depth <= root_depth:
            root_depth = None
    return out


def test_no_raw_colours_outside_tokens():
    bad = [f"{n}: {l.strip()}" for n, l in _outside_tokens(CSS) if COLOUR.search(l)]
    assert not bad, "Use a colour token from :root instead:\n" + "\n".join(bad)


def test_no_raw_lengths_outside_tokens():
    bad = [f"{n}: {l.strip()}" for n, l in _outside_tokens(CSS) if LENGTH.search(l)]
    assert not bad, "Use a size/space token from :root instead:\n" + "\n".join(bad)


def test_dark_mode_is_its_own_palette():
    """Dark mode redefines every colour token rather than relying on an inversion."""
    blocks = re.findall(r":root\s*\{(.*?)\n\s*\}", CSS, flags=re.S)
    light = set(re.findall(r"(--[\w-]+):\s*(?:#|rgb)", blocks[0]))
    dark = set(re.findall(r"(--[\w-]+):\s*(?:#|rgb)", blocks[1]))
    assert light and light == dark, f"colour tokens missing from dark mode: {sorted(light - dark)}"


def test_motion_respects_reduced_motion():
    assert re.search(r"prefers-reduced-motion:\s*reduce\)\s*\{\s*:root\s*\{\s*--dur:\s*0ms", CSS)
    assert "transition:" not in CSS.replace("var(--dur)", "") or all(
        "var(--dur)" in l for l in CSS.splitlines() if "transition:" in l)


def test_root_font_size_is_left_alone():
    """The tokens are in rem; setting the root font size would rescale every one of them."""
    root = re.findall(r":root\s*\{(.*?)\n\s*\}", CSS, flags=re.S)
    assert not any(re.search(r"^\s*font(-size)?\s*:", b, flags=re.M) for b in root)
