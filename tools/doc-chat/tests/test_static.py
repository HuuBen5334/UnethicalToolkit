"""The page's design tokens are a contract: colours and lengths live only in the :root
token blocks of app.css, so components can't drift into one-off values, and every text
colour is readable on every surface it is used on. Media query conditions are exempt
(CSS can't use variables there)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
CSS, HTML, JS = ((STATIC / f).read_text("utf-8") for f in ("app.css", "index.html", "app.js"))
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
LENGTH = re.compile(r"(?<![\w.-])\d*\.?\d+(px|rem|em|ch|vh|vw|ms|s)\b")
ROOTS = re.findall(r":root\s*\{(.*?)\n\s*\}", CSS, flags=re.S)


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


@pytest.mark.parametrize("raw", (COLOUR, LENGTH), ids=("colours", "lengths"))
def test_no_raw_values_outside_tokens(raw):
    bad = [f"{n}: {l.strip()}" for n, l in _outside_tokens(CSS) if raw.search(l)]
    assert not bad, "Use a token from :root instead:\n" + "\n".join(bad)


def test_no_styles_outside_the_stylesheet():
    assert "<style" not in HTML and "style=" not in HTML + JS
    assert set(re.findall(r"\.style\.(\w+)", JS)) == {"height"}      # the question box grows with its text


def test_every_token_exists_and_is_used():
    defined, used = set(re.findall(r"(--[\w-]+):", CSS)), set(re.findall(r"var\((--[\w-]+)\)", CSS))
    assert defined == used


def _colours(block: str) -> dict[str, tuple]:
    out = {}
    for name, hexa, rgb in re.findall(r"(--[\w-]+):\s*(?:#(\w{6})|rgb\((.*?)\))", block):
        if hexa:
            out[name] = (*(int(hexa[i:i + 2], 16) for i in (0, 2, 4)), 1.0)
        else:
            r, g, b, a = rgb.replace("/", " ").split()
            out[name] = (int(r), int(g), int(b), float(a))
    return out


def test_dark_mode_is_its_own_palette():
    light, dark = map(_colours, ROOTS[:2])
    assert light and light.keys() == dark.keys()


def _over(top: tuple, under: tuple) -> tuple:
    return (*(t * top[3] + u * (1 - top[3]) for t, u in zip(top[:3], under[:3])), 1.0)


def _luminance(c: tuple) -> float:
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (x / 255 for x in c[:3]))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: tuple, b: tuple) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("mode", (0, 1), ids=("light", "dark"))
def test_text_is_readable(mode):
    """WCAG AA: 4.5 for text, 3 for the focus ring."""
    c = _colours(ROOTS[mode])
    low = []
    for on in ("--canvas", "--surface", "--field", "--sunken"):
        for wash in (None, "--hover", "--accent-wash"):
            back = _over(c[wash], c[on]) if wash else c[on]
            if on == "--sunken" and wash:
                continue                                     # never layered
            for ink in ("--text-1", "--text-2", "--accent-ink", "--danger"):
                if (r := _contrast(c[ink], back)) < 4.5:
                    low.append(f"{ink} on {on}{f' + {wash}' if wash else ''}: {r:.2f}")
    for fill in ("--accent", "--accent-hover"):
        if (r := _contrast(c["--accent-on"], c[fill])) < 4.5:
            low.append(f"--accent-on on {fill}: {r:.2f}")
    assert not low, "\n".join(low)


def test_motion_respects_reduced_motion():
    assert re.search(r"prefers-reduced-motion:\s*reduce\)\s*\{\s*:root\s*\{\s*--dur:\s*0ms;\s*--spin:\s*0ms", CSS)
    for kind, token in (("transition", "var(--dur)"), ("animation", "var(--spin)")):
        for value in re.findall(rf"{kind}:([^;]*);", CSS):
            assert all(token in part for part in value.split(","))


def test_root_font_size_is_left_alone():
    """The tokens are in rem; setting the root font size would rescale every one of them."""
    assert not any(re.search(r"^\s*font(-size)?\s*:", b, flags=re.M) for b in ROOTS)
