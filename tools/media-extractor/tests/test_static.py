"""The page's design tokens are a contract (web/src/index.css).

Tailwind's default palette, type scale, radii, shadows and breakpoints are switched
off there, so a class outside the tokens builds to nothing, silently. These checks
make that a test failure instead.
"""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web" / "src"
CSS = (WEB / "index.css").read_text()
TSX = {p: p.read_text() for p in sorted(WEB.rglob("*.tsx"))}


def _block(src: str, head: str) -> str:
    """Body of the first `head { ... }` block (braces balanced)."""
    i = src.index(head)
    i = src.index("{", i)
    depth, j = 0, i
    while True:
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i + 1 : j]
        j += 1


THEME = _block(CSS, "@theme")


def _names(ns: str) -> set[str]:
    return set(re.findall(rf"--{ns}-([a-z0-9-]+?)(?:--[a-z-]+)?\s*:", THEME)) - {"*"}


COLORS = _names("color")
SIZES = _names("text")
RADII = _names("radius")
WIDTHS = _names("container")
FONTS = _names("font")
WEIGHTS = _names("font-weight")
BREAKPOINTS = _names("breakpoint")
VARIANTS = {"hover", "focus", "focus-visible", "disabled", "last", "first", "group-hover"} | BREAKPOINTS


def _classes() -> list[tuple[str, str]]:
    """(file, class) for every class in a className="..." or className={`...`}."""
    out = []
    for path, src in TSX.items():
        for m in re.finditer(r'className=(?:"([^"]*)"|\{`((?:[^`])*)`\})', src):
            text = m.group(1) if m.group(1) is not None else m.group(2)
            text = re.sub(r"[\"'{}$?]", " ", text)
            for tok in text.split():
                if re.fullmatch(r"-?[a-z0-9][a-z0-9:.\-/\[\]()#%_,]*", tok) and tok != ":":
                    out.append((path.name, tok))
    return out


CLASSES = _classes()


def _problem(cls: str) -> str | None:
    *variants, base = cls.split(":")
    for v in variants:
        if v not in VARIANTS:
            return f"variant {v}: (use the token palette, which switches itself for dark mode; the one breakpoint is wide:)"
    neg = base.lstrip("-")
    if "[" in neg or "(" in neg:
        return "one-off value: add a token instead"
    m = re.fullmatch(r"(bg|text|border(?:-[trblxy])?|divide|ring|outline|accent|fill|stroke|decoration|placeholder|caret)-([a-z][a-z0-9-]*)", neg)
    if m:
        prefix, name = m.groups()
        if prefix == "text" and name in SIZES | {"left", "right", "center"}:
            return None
        if prefix.startswith("border") and (name in {"dashed", "solid", "none"} or re.fullmatch(r"[trblxy](-\d+)?", name)):
            return None
        if prefix == "divide" and name in {"x", "y"}:
            return None
        return None if name in COLORS else f"colour {name!r} isn't a token"
    m = re.fullmatch(r"rounded(?:-[trbl]{1,2})?-([a-z0-9]+)", neg)
    if m:
        return None if m.group(1) in RADII else f"radius {m.group(1)!r} isn't a token"
    if neg == "rounded":
        return "use rounded-1 or rounded-2"
    if neg.startswith(("shadow", "drop-shadow", "blur", "backdrop-")):
        return "no shadows or blur: surfaces are separated by hairlines"
    m = re.fullmatch(r"(?:min-|max-)?w-([a-z][a-z-]*)", neg)
    if m and m.group(1) not in {"full", "screen", "auto", "fit", "min", "max"}:
        return None if m.group(1) in WIDTHS else f"width {m.group(1)!r} isn't a token"
    m = re.fullmatch(r"font-([a-z]+)", neg)
    if m:
        return None if m.group(1) in FONTS | WEIGHTS else f"font {m.group(1)!r} isn't a token"
    return None


def test_tokens_were_found():
    # Guards the parser itself: an empty set would make every check below pass.
    assert {"canvas", "ink-1", "accent", "danger"} <= COLORS
    assert {"s", "m", "l", "xl"} <= SIZES
    assert RADII and WIDTHS and BREAKPOINTS == {"wide"}
    assert len(CLASSES) > 200


def test_classes_use_only_tokens():
    bad = sorted({f"{f}: {c}: {why}" for f, c in CLASSES if (why := _problem(c))})
    assert not bad, "\n".join(bad)


def test_no_raw_colours_or_styles_in_components():
    for path, src in TSX.items():
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", src), f"{path.name}: raw colour"
        for m in re.finditer(r"style=\{\{([^}]*)\}\}", src):
            assert re.fullmatch(r"\s*width:\s*`\$\{[^`]+\}%`\s*", m.group(1)), f"{path.name}: inline style {m.group(1)!r}"


def test_css_values_come_from_tokens():
    # Outside :root (raw values) and @theme (Tailwind's token names), no raw colours or lengths.
    rest = CSS
    for head in ("@theme",):
        rest = rest.replace(_block(rest, head), "")
    rest = re.sub(r":root\s*\{[^}]*\}", "", rest)
    for line in rest.splitlines():
        if line.lstrip().startswith("@media"):
            continue
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", line), f"raw colour: {line.strip()}"
        assert not re.search(r"(?<![\w-])\d*\.?\d+(px|rem|em|vh|vw)\b", line), f"raw length: {line.strip()}"


def test_dark_mode_redefines_every_colour():
    light = re.search(r":root\s*\{([^}]*)\}", CSS).group(1)
    dark = re.search(r"prefers-color-scheme:\s*dark\)\s*\{\s*:root\s*\{([^}]*)\}", CSS).group(1)
    colour = lambda body: {n for n, v in re.findall(r"--([a-z0-9-]+):\s*([^;]+);", body) if re.match(r"#|rgb", v.strip())}
    assert colour(light) and colour(light) <= colour(dark), colour(light) - colour(dark)


def test_reduced_motion_stops_transitions():
    assert re.search(r"prefers-reduced-motion:\s*reduce\)\s*\{\s*:root\s*\{\s*--dur:\s*0ms", CSS)
    assert "--default-transition-duration: var(--dur)" in THEME
