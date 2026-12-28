"""How the on-stream instrument looks: the case, the glass, the digits (#611).

The meter readout and the power graph go on stream as one instrument: a metal
case, recessed glass, seven-segment digits with a soft glow and faint unlit
segments behind them. A theme is the colours and strengths that make that up,
and ``[telemetry_overlay] theme`` picks one. Both on-stream surfaces draw from
it: the Browser-source pages (as CSS custom properties, see :func:`css_variables`)
and the burnt-in overlay (as Qt colours).

**Digits either follow the series palette or are one colour.** ``digits=None``
keeps voltage, current and power in their palette colours, so a number matches
its line on the graph. A one-colour theme (amber, phosphor, …) paints them all
the same, and the graph tells its lines apart by style instead
(:data:`MONO_LINE_STYLES`).

Not to be confused with :mod:`benchhud.themes`, which is the app's own light
and dark look. Qt-free on purpose: the browser pages, the config and the tests
import it.
"""

from __future__ import annotations

from dataclasses import dataclass

from benchhud.palette import SeriesPalette, palette

#: ``[telemetry_overlay] layout`` values: the four PSU readouts in one row, or 2 x 2.
LAYOUTS = ("strip", "compact")
DEFAULT_LAYOUT = "strip"


@dataclass(frozen=True)
class InstrumentTheme:
    """One look for the instrument. Colours are ``#rrggbb``."""

    label: str
    #: The case, top to bottom: the lit top edge, just under it, the middle, the bottom.
    bezel: tuple[str, str, str, str]
    #: The case's outer edge line.
    edge: str
    #: The glass behind the digits, top to bottom.
    glass: tuple[str, str, str]
    #: Captions and the DMM's mode label.
    caption: str
    #: One colour for every digit and line, or ``None`` for the series palette's.
    digits: str | None
    #: The DMM's value and unit.
    dmm: str
    #: The graph's grid lines: a colour and its alpha (0-255).
    grid: tuple[str, int]
    #: How bright the unlit "8" segments behind a value are (alpha, 0-255).
    ghost: int
    #: How strong the glow round the digits and lines is (0 = none).
    glow: float
    #: How visible the brushed streaks on the case are (alpha, 0-255).
    brushing: int

    @property
    def mono(self) -> bool:
        return self.digits is not None


THEMES: dict[str, InstrumentTheme] = {
    "graphite": InstrumentTheme(
        label="Graphite",
        bezel=("#4d4f57", "#36383f", "#26272c", "#17181b"),
        edge="#0a0a0c",
        glass=("#050608", "#0b0d11", "#101318"),
        caption="#8b93a1",
        digits=None,
        dmm="#8fe3f2",
        grid=("#8fe3f2", 18),
        ghost=13,
        glow=0.9,
        brushing=9,
    ),
    "burnwright": InstrumentTheme(
        label="Burnwright",
        bezel=("#3a3b46", "#2a2b33", "#1e1f26", "#141519"),
        edge="#08080a",
        glass=("#06070a", "#0b0c11", "#0f1117"),
        caption="#6f7a8c",
        digits="#8fe3f2",
        dmm="#ffb347",
        grid=("#8fe3f2", 18),
        ghost=14,
        glow=1.0,
        brushing=7,
    ),
    "aluminium": InstrumentTheme(
        label="Aluminium",
        bezel=("#d9dbe0", "#b9bcc3", "#9fa3ab", "#7d8189"),
        edge="#4a4d53",
        glass=("#050608", "#0b0d11", "#101318"),
        caption="#8b93a1",
        digits=None,
        dmm="#ffffff",
        grid=("#ffffff", 16),
        ghost=12,
        glow=0.6,
        brushing=22,
    ),
    "amber-vfd": InstrumentTheme(
        label="Amber VFD",
        bezel=("#3a3530", "#2a2622", "#1e1b18", "#121010"),
        edge="#050404",
        glass=("#080503", "#0d0805", "#120b06"),
        caption="#9a6a2c",
        digits="#ffb347",
        dmm="#ffb347",
        grid=("#ffb347", 20),
        ghost=18,
        glow=1.1,
        brushing=6,
    ),
    "teal-vfd": InstrumentTheme(
        label="Teal VFD",
        bezel=("#33373a", "#25282b", "#1b1d1f", "#101213"),
        edge="#000000",
        glass=("#020605", "#040a09", "#060e0c"),
        caption="#3f9c8c",
        digits="#5cf2d6",
        dmm="#5cf2d6",
        grid=("#5cf2d6", 20),
        ghost=16,
        glow=1.15,
        brushing=5,
    ),
    "phosphor": InstrumentTheme(
        label="Phosphor",
        bezel=("#2b2d2f", "#1d1f20", "#151617", "#0d0e0f"),
        edge="#000000",
        glass=("#010301", "#030703", "#050a05"),
        caption="#3f8f4f",
        digits="#39ff6a",
        dmm="#39ff6a",
        grid=("#39ff6a", 22),
        ghost=16,
        glow=1.2,
        brushing=4,
    ),
    "red-led": InstrumentTheme(
        label="Red LED",
        bezel=("#2e2e30", "#202022", "#18181a", "#0e0e0f"),
        edge="#000000",
        glass=("#0a0101", "#100202", "#140303"),
        caption="#9a3a3a",
        digits="#ff3b30",
        dmm="#ff3b30",
        grid=("#ff3b30", 22),
        ghost=20,
        glow=1.0,
        brushing=4,
    ),
    "classic": InstrumentTheme(
        label="Classic LCD",
        bezel=("#5b6a70", "#45545a", "#38464c", "#2a363b"),
        edge="#1c2629",
        glass=("#7fc3d4", "#86cddf", "#8ed3e4"),
        caption="#0a3a45",
        digits="#062028",
        dmm="#062028",
        grid=("#062028", 40),
        ghost=22,
        glow=0.0,
        brushing=6,
    ),
}

DEFAULT_THEME = "graphite"


def theme(name: str = DEFAULT_THEME) -> InstrumentTheme:
    """The named theme, or the default for an unknown name."""
    return THEMES.get(name, THEMES[DEFAULT_THEME])


def layout(name: str) -> str:
    """``name`` if it's a layout, else the default."""
    return name if name in LAYOUTS else DEFAULT_LAYOUT


#: How a one-colour theme's graph tells its lines apart: (width factor, dash
#: pattern in line widths, alpha 0-1) per series, in V, A, W order. Current is
#: the one worth watching (a short pulling current), so it's the boldest.
MONO_LINE_STYLES: tuple[tuple[float, tuple[float, ...], float], ...] = (
    (1.0, (), 0.6),
    (1.6, (), 1.0),
    (1.0, (3.0, 2.0), 0.85),
)

#: The same for a theme with a colour per series. Power is dashed here too: at
#: a steady voltage it's a scaled copy of current, so after normalising the two
#: land on the same pixels, and a solid power line drawn last would hide
#: current completely (#612). Dashed, current shows through the gaps.
COLOUR_LINE_STYLES: tuple[tuple[float, tuple[float, ...], float], ...] = (
    (1.0, (), 1.0),
    (1.0, (), 1.0),
    (1.0, (3.0, 2.0), 1.0),
)


def line_styles(mono: bool) -> tuple[tuple[float, tuple[float, ...], float], ...]:
    """The graph's (width factor, dash, alpha) per series, V, A, W order."""
    return MONO_LINE_STYLES if mono else COLOUR_LINE_STYLES


@dataclass(frozen=True)
class Colours:
    """A theme's colours resolved against a series palette: one per quantity."""

    voltage: str
    current: str
    power: str
    max_current: str


def resolve(look: InstrumentTheme, series: SeriesPalette | None = None) -> Colours:
    """The digit and line colour per quantity: the theme's one colour, or the palette's."""
    if look.digits is not None:
        d = look.digits
        return Colours(d, d, d, d)
    s = series or palette()
    return Colours(s.voltage, s.current, s.power, s.max_current)


def rgba(colour: str, alpha: int) -> str:
    """``#rrggbb`` plus an alpha (0-255) as a CSS ``rgba()``."""
    r, g, b = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r}, {g}, {b}, {max(0, min(255, alpha)) / 255:.3f})"


def css_variables(look: InstrumentTheme, series: SeriesPalette | None = None) -> dict[str, str]:
    """The theme as the CSS custom properties ``panel.css`` reads.

    Built here, from checked values, so nothing reaches a page's styles as free
    text: every value is a colour this module wrote or a number.
    """
    colours = resolve(look, series)
    out = {
        "--case-0": look.bezel[0],
        "--case-1": look.bezel[1],
        "--case-2": look.bezel[2],
        "--case-3": look.bezel[3],
        "--case-edge": look.edge,
        "--brushing": rgba("#ffffff", look.brushing),
        "--glass-0": look.glass[0],
        "--glass-1": look.glass[1],
        "--glass-2": look.glass[2],
        "--caption": look.caption,
        "--dmm": look.dmm,
        "--grid": rgba(*look.grid),
        "--ghost-alpha": f"{look.ghost / 255:.3f}",
        "--glow": f"{look.glow:.2f}",
    }
    for name in ("voltage", "current", "power", "max_current"):
        out[f"--digit-{name.replace('_', '-')}"] = getattr(colours, name)
    return out


def page_theme(name: str, layout_name: str, series: SeriesPalette | None = None) -> dict:
    """What a browser-source page needs to dress itself: variables, glow, layout."""
    look = theme(name)
    return {
        "name": name if name in THEMES else DEFAULT_THEME,
        "variables": css_variables(look, series),
        "mono": look.mono,
        "glow": look.glow,
        "grid": rgba(*look.grid),
        "layout": layout(layout_name),
    }
