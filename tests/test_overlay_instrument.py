"""The burnt-in instrument (#611): one case, themed, meter and trend."""

from __future__ import annotations

import numpy as np
import pytest

from benchhud.config import GraphOverlayConfig, TelemetryOverlayConfig
from benchhud.instruments.power_history import PowerSample
from benchhud.overlay.graph import build_graph_model, graph_part
from benchhud.overlay.instrument import (
    GraphPart,
    MeterPart,
    dmm_label,
    draw_instrument_overlay,
    ghost_of,
    instrument_bgra,
    render_instrument,
    trend_legend,
)
from benchhud.overlay.instrument_theme import THEMES
from benchhud.overlay.telemetry import (
    MeterReadout,
    _qimage_to_bgra,
    build_model,
    meter_part,
    render_overlay_image,
)
from benchhud.palette import palette

_READOUT = MeterReadout(
    voltage="5.02",
    current="0.412",
    power="2.07",
    max_current="0.655",
    dmm_mode="DCV",
    dmm_value="3.297",
    dmm_unit="V",
)


def _meter(**overrides):
    return meter_part(build_model(_READOUT, TelemetryOverlayConfig(**overrides)))


def _samples() -> list[PowerSample]:
    return [PowerSample(t=float(i), voltage=5.0, current=0.1 + 0.02 * (i % 5)) for i in range(30)]


def _pixels(image) -> np.ndarray:
    """BGRA pixels of an image, as an (h, w, 4) array."""
    return _qimage_to_bgra(image)


def _has_colour(pixels: np.ndarray, hex_colour: str, tolerance: int = 40) -> bool:
    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
    diff = np.abs(pixels[:, :, :3].astype(int) - np.array([b, g, r])).max(axis=2)
    return bool((diff <= tolerance).any())


def test_ghost_segments_match_the_pages():
    """Same rule as instrument.js's ghostOf, so both surfaces read alike."""
    assert ghost_of("3.297") == "8.888"
    assert ghost_of("-0.12") == "88.88"
    assert ghost_of("OL.") == "OL."
    assert ghost_of("—") == ""
    assert ghost_of("") == ""


@pytest.mark.parametrize("name", sorted(THEMES))
def test_every_theme_renders_a_whole_case(qtbot, name):
    image = render_instrument(_meter(), graph_part(build_graph_model(_samples(), 60)), look=name)
    pixels = _pixels(image)
    assert image.width() > image.height() > 0
    # Opaque inside, transparent only at the rounded corners.
    assert pixels[image.height() // 2, image.width() // 2, 3] == 255
    assert pixels[0, 0, 3] < 255


def test_graphite_digits_wear_the_series_colours(qtbot):
    pixels = _pixels(render_overlay_image(build_model(_READOUT, TelemetryOverlayConfig())))
    for colour in (palette().voltage, palette().current, palette().power):
        assert _has_colour(pixels, colour), colour


def test_a_one_colour_theme_paints_over_the_series_colours(qtbot):
    image = render_overlay_image(build_model(_READOUT, TelemetryOverlayConfig()), look="amber-vfd")
    pixels = _pixels(image)
    assert _has_colour(pixels, THEMES["amber-vfd"].digits)
    assert not _has_colour(pixels, palette().power, tolerance=30)


def test_compact_is_narrower_and_taller_than_the_strip(qtbot):
    model = build_model(_READOUT, TelemetryOverlayConfig())
    strip = render_overlay_image(model, layout="strip")
    compact = render_overlay_image(model, layout="compact")
    assert compact.width() < strip.width()
    assert compact.height() > strip.height()


def test_the_case_scales(qtbot):
    model = build_model(_READOUT, TelemetryOverlayConfig())
    small = render_overlay_image(model, 1.0)
    big = render_overlay_image(model, 2.0)
    assert big.width() > 1.6 * small.width()


def test_nothing_to_show_is_a_null_image(qtbot):
    from benchhud.overlay.instrument import MeterPart

    assert render_instrument(None, None).isNull()
    assert render_instrument(MeterPart(dmm=None, cells=()), None).isNull()


def test_the_meter_with_a_trend_is_taller_but_no_wider(qtbot):
    meter_only = render_instrument(_meter(), None)
    both = render_instrument(_meter(), graph_part(build_graph_model(_samples(), 60)))
    assert both.width() == meter_only.width()
    assert both.height() > meter_only.height()


def test_glow_brightens_round_the_digits_and_classic_has_none(qtbot):
    """The glow is the only difference between graphite and the same look with
    glow off, and it only ever lightens."""
    from dataclasses import replace

    from benchhud.overlay import instrument_theme

    meter = _meter()
    lit = _pixels(render_instrument(meter, None, look="graphite")).astype(int)
    flat_theme = replace(THEMES["graphite"], glow=0.0)
    instrument_theme.THEMES["flat-test"] = flat_theme
    try:
        flat = _pixels(render_instrument(meter, None, look="flat-test")).astype(int)
    finally:
        del instrument_theme.THEMES["flat-test"]
    assert (lit[:, :, :3] >= flat[:, :, :3] - 1).all()
    assert (lit[:, :, :3] - flat[:, :, :3]).sum() > 0
    assert THEMES["classic"].glow == 0


def test_the_waiting_trend_still_draws_its_case(qtbot):
    image = render_instrument(None, graph_part(build_graph_model([], 60)))
    assert not image.isNull() and image.width() > image.height()


def test_a_one_colour_trend_draws_each_line_differently(qtbot):
    """V, A and W at the same height in phosphor: the three styles differ, so the
    rows they draw on differ in brightness or gaps."""
    flat = ((0.0, 0.5), (1.0, 0.5))
    rows = []
    for k in range(3):
        lines = tuple(flat if i == k else () for i in range(3))
        part = GraphPart(lines=lines, reference=(), legend=("", "", ""), waiting=False)
        rows.append(_pixels(render_instrument(None, part, look="phosphor")).astype(int).sum())
    assert len(set(rows)) == 3


def test_draw_instrument_overlay_uses_the_meters_corner_and_theme(qtbot):
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    meter = TelemetryOverlayConfig(enabled=True, corner="top-right", theme="red-led")
    graph = GraphOverlayConfig(enabled=True, corner="top-right")
    out = draw_instrument_overlay(frame, _READOUT, _samples(), meter, graph)
    assert out[:360, 640:].any() and not out[360:].any() and not out[:, :640].any()
    assert _has_colour(
        np.dstack([out, np.full(out.shape[:2], 255, np.uint8)]), THEMES["red-led"].digits
    )


def test_the_case_draws_the_same_every_frame(qtbot):
    """The brushed streaks are a fixed pattern: a random one would shimmer on stream."""
    first = _pixels(render_instrument(_meter(), None, look="aluminium"))
    second = _pixels(render_instrument(_meter(), None, look="aluminium"))
    assert np.array_equal(first, second)


def test_a_one_colour_power_line_is_dashed(qtbot):
    """Along a flat power line in phosphor, the dashes leave darker gaps that a
    solid voltage line doesn't."""
    flat = ((0.0, 0.5), (1.0, 0.5))

    def contrast(k: int) -> float:
        lines = tuple(flat if i == k else () for i in range(3))
        part = GraphPart(lines=lines, reference=(), legend=("", "", ""), waiting=False)
        pixels = _pixels(render_instrument(None, part, look="phosphor", scale=2.0)).astype(int)
        green = pixels[:, :, 1]
        row = int(
            np.argmax(green[:, pixels.shape[1] // 2 - 40 : pixels.shape[1] // 2 + 40].sum(axis=1))
        )
        along = green[row, pixels.shape[1] // 4 : 3 * pixels.shape[1] // 4]
        return along.min() / along.max()

    assert contrast(0) > 0.8  # voltage: solid
    assert contrast(2) < 0.6  # power: dashed


def test_a_steady_voltage_power_line_doesnt_hide_current(qtbot):
    """#612: with V steady, power is a scaled copy of current, so both normalise
    onto the same line. Graphite draws power last; dashed, current still shows."""
    flat = ((0.0, 0.5), (1.0, 0.5))
    part = GraphPart(lines=((), flat, flat), reference=(), legend=("", "", ""), waiting=False)
    pixels = _pixels(render_instrument(None, part, look="graphite", scale=2.0))

    def distance(hex_colour: str) -> np.ndarray:
        r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
        return np.abs(pixels[:, :, :3].astype(int) - np.array([b, g, r])).max(axis=2)

    to_current, to_power = distance(palette().current), distance(palette().power)
    # A pixel counts for the colour it's nearest, if it's anywhere near one:
    # the glow tints the gaps a little, so a tight match would be fragile.
    current = int(((to_current < to_power) & (to_current <= 48)).sum())
    power = int(((to_power < to_current) & (to_power <= 48)).sum())
    # Hundreds of current pixels in the gaps; a solid glow or round caps
    # over the gaps leave a handful at most.
    assert current > 200
    assert power > 200


def test_the_meter_overlay_alone_wears_its_theme(qtbot):
    from benchhud.overlay.telemetry import draw_telemetry_overlay

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    config = TelemetryOverlayConfig(enabled=True, theme="red-led")
    out = draw_telemetry_overlay(frame, _READOUT, config)
    with_alpha = np.dstack([out, np.full(out.shape[:2], 255, np.uint8)])
    assert _has_colour(with_alpha, THEMES["red-led"].digits)
    assert not _has_colour(with_alpha, palette().voltage, tolerance=30)


def test_the_dmm_label_drops_its_mode_when_there_is_none():
    """No reading or an error leaves the mode as "DMM": never "DMM  DMM"."""
    assert dmm_label("VOLT:DC") == "DMM  VOLT:DC"
    assert dmm_label("DMM") == "DMM"
    assert dmm_label("") == "DMM"


@pytest.mark.parametrize(
    ("mode", "value", "unit"),
    [("VOLT:DC", "12.3456", "V"), ("RES", "1.23457e+06", "Ω"), ("CURR:AC", "-0.000123", "A")],
)
@pytest.mark.parametrize("show_psu", [True, False])
def test_a_long_dmm_reading_never_prints_over_its_label_or_gets_cut(
    qtbot, mode, value, unit, show_psu
):
    """The meter's real modes (VOLT:DC) and the dock's :g values (1.23457e+06)
    in the compact layout, where the DMM row can set the case's width."""
    from PySide6.QtGui import QFontMetrics

    from benchhud.overlay.instrument import _DMM_LABEL_PX, _DMM_VALUE_PX, _digit_font, _label_font

    readout = MeterReadout(dmm_mode=mode, dmm_value=value, dmm_unit=unit)
    model = build_model(readout, TelemetryOverlayConfig(show_psu=show_psu))
    part = meter_part(model)
    pixels = _pixels(render_instrument(part, None, layout_name="compact"))
    lit = THEMES["graphite"].dmm
    r, g, b = (int(lit[i : i + 2], 16) for i in (1, 3, 5))
    top = pixels[: round(_DMM_VALUE_PX * 1.6)]
    near = np.abs(top[:, :, :3].astype(int) - np.array([b, g, r])).max(axis=2) <= 24
    columns = np.flatnonzero(near.any(axis=0))
    label_end = 12 + QFontMetrics(_label_font(_DMM_LABEL_PX, 1.4)).horizontalAdvance(
        dmm_label(mode)
    )
    assert columns.min() > label_end  # the value starts after the label
    value_w = QFontMetrics(_digit_font(_DMM_VALUE_PX)).horizontalAdvance(value)
    assert columns.max() - columns.min() >= value_w * 0.8  # and none of it was cut


def test_a_dmm_only_meter_leaves_the_values_on_the_trend():
    """Without the PSU readouts nothing else shows V, A and W on stream."""
    assert trend_legend(False, "graphite") == "values"
    assert trend_legend(False, "phosphor") == "values"
    assert trend_legend(True, "graphite") == "none"
    assert trend_legend(True, "phosphor") == "labels"


def test_a_dmm_only_shared_corner_puts_the_values_on_the_trend(qtbot, monkeypatch):
    from benchhud.overlay import instrument

    drawn = []
    real = instrument.instrument_bgra

    def recording(meter, graph, *args):
        drawn.append(graph.legend)
        return real(meter, graph, *args)

    monkeypatch.setattr(instrument, "instrument_bgra", recording)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    graph = GraphOverlayConfig(enabled=True, corner="bottom-left")
    for show_psu in (True, False):
        meter = TelemetryOverlayConfig(enabled=True, corner="bottom-left", show_psu=show_psu)
        draw_instrument_overlay(frame, _READOUT, _samples(), meter, graph)
    beside_readouts, dmm_only = drawn
    assert beside_readouts == ("", "", "")
    assert [text.split()[0] for text in dmm_only] == ["V", "A", "W"]
    assert all(len(text.split()) == 3 for text in dmm_only)  # letter, value, unit


def test_the_rendered_array_is_cached_and_read_only(qtbot):
    instrument_bgra.cache_clear()
    part = _meter()
    first = instrument_bgra(part, None)
    second = instrument_bgra(part, None)
    assert first is second
    assert instrument_bgra.cache_info().hits == 1
    assert not first.flags.writeable
    assert instrument_bgra(MeterPart(dmm=None, cells=()), None) is None


@pytest.mark.parametrize("scale", [0.5, 1.0, 1.7, 2.5])
@pytest.mark.parametrize("layout_name", ["strip", "compact"])
def test_a_readouts_value_starts_below_its_caption(qtbot, scale, layout_name):
    """#615: the digits' box starts under the caption's, and both fit the cell."""
    from benchhud.overlay.instrument import _Layout, cell_rows

    lay = _Layout(scale, layout_name == "compact", _meter())
    caption_top, value_top = cell_rows(lay, 100.0)
    assert value_top >= caption_top + lay.caption_h + 1
    assert value_top + lay.value_h <= 100.0 + lay.cell_h
