"""The on-stream instrument's themes (#611): the table, resolving, the page's CSS."""

from __future__ import annotations

import re

import pytest

from benchhud.config import Config, load
from benchhud.overlay.instrument_theme import (
    COLOUR_LINE_STYLES,
    DEFAULT_LAYOUT,
    DEFAULT_THEME,
    LAYOUTS,
    MONO_LINE_STYLES,
    THEMES,
    css_variables,
    layout,
    line_styles,
    page_theme,
    resolve,
    rgba,
    theme,
)
from benchhud.palette import PALETTES, palette

HEX = re.compile(r"^#[0-9a-f]{6}$")
RGBA = re.compile(r"^rgba\(\d{1,3}, \d{1,3}, \d{1,3}, [01]\.\d{3}\)$")
NUMBER = re.compile(r"^\d+\.\d+$")

ALL_EIGHT = {
    "graphite",
    "burnwright",
    "aluminium",
    "amber-vfd",
    "teal-vfd",
    "phosphor",
    "red-led",
    "classic",
}


def test_the_eight_themes_ship_with_graphite_the_default() -> None:
    assert set(THEMES) == ALL_EIGHT
    assert DEFAULT_THEME == "graphite"
    assert Config().telemetry_overlay.theme == "graphite"
    assert Config().telemetry_overlay.layout == "strip"


@pytest.mark.parametrize("name", sorted(ALL_EIGHT))
def test_every_colour_in_a_theme_is_plain_hex(name: str) -> None:
    look = THEMES[name]
    colours = [*look.bezel, look.edge, *look.glass, look.caption, look.dmm, look.grid[0]]
    if look.digits is not None:
        colours.append(look.digits)
    assert all(HEX.match(c) for c in colours), colours
    assert 0 <= look.grid[1] <= 255 and 0 <= look.ghost <= 255 and 0 <= look.brushing <= 255


def test_an_unknown_theme_or_layout_falls_back_to_the_default() -> None:
    assert theme("no-such-theme") is THEMES[DEFAULT_THEME]
    assert layout("sideways") == DEFAULT_LAYOUT
    assert layout("compact") == "compact"
    assert set(LAYOUTS) == {"strip", "compact"}


def test_graphite_keeps_the_series_palette_so_numbers_match_their_lines() -> None:
    series = PALETTES["okabe-ito"]
    c = resolve(THEMES["graphite"], series)
    assert (c.voltage, c.current, c.power) == (series.voltage, series.current, series.power)
    assert c.max_current == series.current
    assert not THEMES["graphite"].mono


def test_a_one_colour_theme_paints_every_quantity_the_same() -> None:
    c = resolve(THEMES["amber-vfd"], palette())
    assert {c.voltage, c.current, c.power, c.max_current} == {THEMES["amber-vfd"].digits}
    assert THEMES["amber-vfd"].mono


def test_one_colour_lines_are_told_apart_by_style() -> None:
    assert len(MONO_LINE_STYLES) == 3
    assert len(set(MONO_LINE_STYLES)) == 3
    widths = [w for w, _, _ in MONO_LINE_STYLES]
    assert widths.index(max(widths)) == 1  # current, the one worth watching, is boldest


def test_rgba_is_a_css_colour_with_a_clamped_alpha() -> None:
    assert rgba("#ff8000", 255) == "rgba(255, 128, 0, 1.000)"
    assert rgba("#000000", 0) == "rgba(0, 0, 0, 0.000)"
    assert rgba("#000000", 999) == "rgba(0, 0, 0, 1.000)"


@pytest.mark.parametrize("name", sorted(ALL_EIGHT))
def test_css_variables_are_only_colours_and_numbers(name: str) -> None:
    """Nothing reaches a page's styles as free text: every value is checked."""
    variables = css_variables(THEMES[name])
    assert all(key.startswith("--") for key in variables)
    for key, value in variables.items():
        assert HEX.match(value) or RGBA.match(value) or NUMBER.match(value), (key, value)


def test_css_variables_carry_each_quantitys_digit_colour() -> None:
    variables = css_variables(THEMES["graphite"], palette())
    assert variables["--digit-voltage"] == palette().voltage
    assert variables["--digit-max-current"] == palette().current
    assert variables["--case-0"] == THEMES["graphite"].bezel[0]
    assert variables["--glass-2"] == THEMES["graphite"].glass[2]


def test_page_theme_names_what_it_actually_drew() -> None:
    assert page_theme("phosphor", "compact")["name"] == "phosphor"
    assert page_theme("phosphor", "compact")["layout"] == "compact"
    assert page_theme("phosphor", "compact")["mono"] is True
    fallback = page_theme("bogus", "bogus")
    assert fallback["name"] == DEFAULT_THEME
    assert fallback["layout"] == DEFAULT_LAYOUT
    assert fallback["mono"] is False


def test_theme_and_layout_load_from_the_config_file(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[telemetry_overlay]\ntheme = "teal-vfd"\nlayout = "compact"\n')
    cfg = load(path)
    assert cfg.telemetry_overlay.theme == "teal-vfd"
    assert cfg.telemetry_overlay.layout == "compact"


def test_a_wrong_kind_of_theme_value_keeps_the_default(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[telemetry_overlay]\ntheme = 3\nlayout = true\n")
    cfg = load(path)
    assert cfg.telemetry_overlay.theme == "graphite"
    assert cfg.telemetry_overlay.layout == "strip"


def test_power_is_dashed_in_every_theme():
    """At a steady voltage power normalises onto the current line; solid, it
    would hide current wherever it's drawn last (#612)."""
    assert line_styles(True) is MONO_LINE_STYLES
    assert line_styles(False) is COLOUR_LINE_STYLES
    for mono in (True, False):
        v, a, w = line_styles(mono)
        assert w[1] and not a[1] and not v[1]
