"""Paint the on-stream instrument: the meter readout, the power trend, or both (#611).

One case holds whatever is on: the DMM line, the four PSU readouts, the trend.
The meter overlay and the graph overlay each draw through here on their own,
and when they share a corner the window draws them as one instrument instead of
two boxes stacked. The look comes from :mod:`benchhud.overlay.instrument_theme`,
the same theme the browser-source pages wear.

How it's built, outside in:

* **The case**: a metal shade lit from above, fine brushed streaks, a lit lip.
* **Glass**: a recessed dark window per section, a faint sheen on its top part.
* **Digits**: the DSEG face, with the unlit "8" segments faintly behind each
  value, like a real display.
* **Glow**: the digits and lines are also painted on a second layer, blurred and
  added over the first. Cheap enough per frame at stream sizes; a theme with no
  glow skips it.

The streaks are a fixed pattern, not random per frame, or the case would shimmer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)

from benchhud.overlay.graph import WAITING
from benchhud.overlay.instrument_theme import (
    DEFAULT_LAYOUT,
    DEFAULT_THEME,
    Colours,
    InstrumentTheme,
    layout,
    line_styles,
    resolve,
    theme,
)
from benchhud.palette import SeriesPalette, palette
from benchhud.shell.fonts import seven_segment_family, stream_font

# Base sizes in pixels at scale 1.0 (a 1280-wide frame, see telemetry.auto_scale).
_PAD = 10  # case edge to glass
_GAP = 6  # between glass windows
_CASE_RADIUS = 9
_GLASS_RADIUS = 5
_CAPTION_PX = 8.5
_VALUE_PX = 22
_UNIT_PX = 9
_DMM_LABEL_PX = 11
_DMM_VALUE_PX = 34
_DMM_UNIT_PX = 13
_LEGEND_PX = 10
_PLOT_W = 320  # the graph's plot on its own
_PLOT_H = 92
_CELL_PAD = 7

#: Worst-case value the meter shows: sign, three integer digits, two decimals.
_WIDEST_VALUE = "-000.00"
_PLACEHOLDER = "—"

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_RIGHT_BOTTOM = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom
#: How much wider than its line a series' glow is drawn.
_GLOW_WIDTH = 1.6
_TOP_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop


def dmm_label(mode: str) -> str:
    """The DMM row's label: "DMM" and the meter's mode, or just "DMM" when the
    meter reports none (no reading, or an error). Matches ``instrument.js``."""
    return f"DMM  {mode}" if mode and mode != "DMM" else "DMM"


def ghost_of(value: str) -> str:
    """The unlit segments behind ``value``: every digit (and a sign) an 8.

    Matches ``ghostOf`` in ``instrument.js``. A placeholder has none.
    """
    if not value or value == _PLACEHOLDER:
        return ""
    return "".join("8" if c.isdigit() or c in "-—" else c for c in value)


@dataclass(frozen=True)
class MeterPart:
    """The meter half: the DMM line (mode, value, unit) and the PSU readouts.

    ``cells`` is ``(caption, value, unit, series colour)`` per readout.
    """

    dmm: tuple[str, str, str] | None
    cells: tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True)
class GraphPart:
    """The trend half: polylines per series (x, y in 0..1), the legend's texts."""

    lines: tuple[tuple[tuple[float, float], ...], ...]
    reference: tuple[tuple[float, float], ...]
    legend: tuple[str, ...]  # one per series; empty strings hide the legend
    waiting: bool  # no line to draw yet: show the waiting text
    scale: float = 1.0  # the graph's own size multiplier (its plot height)


def _digit_font(px: float) -> QFont:
    font = QFont()
    family = seven_segment_family()
    if family:
        font.setFamily(family)
    font.setPixelSize(max(6, round(px)))
    font.setBold(True)
    return font


def _label_font(px: float, spacing: float = 0.0) -> QFont:
    font = stream_font()
    font.setPixelSize(max(5, round(px)))
    font.setBold(True)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def _colour(hex_colour: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_colour)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


class _Layout:
    """Every size for one render, worked out once from the scale."""

    def __init__(self, factor: float, compact: bool, meter: MeterPart | None) -> None:
        self.f = factor
        self.pad = max(3, round(_PAD * factor))
        self.gap = max(2, round(_GAP * factor))
        self.case_r = max(3, round(_CASE_RADIUS * factor))
        self.glass_r = max(2, round(_GLASS_RADIUS * factor))
        self.cell_pad = max(2, round(_CELL_PAD * factor))
        self.caption = _label_font(_CAPTION_PX * factor, 1.1 * factor)
        self.value = _digit_font(_VALUE_PX * factor)
        self.unit = _label_font(_UNIT_PX * factor)
        self.dmm_label = _label_font(_DMM_LABEL_PX * factor, 1.4 * factor)
        self.dmm_value = _digit_font(_DMM_VALUE_PX * factor)
        self.dmm_unit = _label_font(_DMM_UNIT_PX * factor)
        self.legend = _label_font(_LEGEND_PX * factor, 0.6 * factor)
        caption_fm = QFontMetrics(self.caption)
        value_fm = QFontMetrics(self.value)
        unit_fm = QFontMetrics(self.unit)
        self.caption_h = caption_fm.height()
        self.value_h = value_fm.height()
        self.unit_w = unit_fm.horizontalAdvance("W")
        self.columns = 2 if compact else 4
        widest_caption = max(
            (caption_fm.horizontalAdvance(c[0]) for c in meter.cells) if meter else (0,),
            default=0,
        )
        self.cell_w = (
            max(
                value_fm.horizontalAdvance(_WIDEST_VALUE) + self.unit_w + round(3 * factor),
                widest_caption,
            )
            + 2 * self.cell_pad
        )
        self.cell_h = self.caption_h + self.value_h + round(6 * factor)
        dmm_fm = QFontMetrics(self.dmm_value)
        self.dmm_h = dmm_fm.height() + round(8 * factor)
        self.dmm_gap = round(16 * factor)  # between the label and the value
        mode, value, unit = meter.dmm if meter and meter.dmm else ("", "", "")
        unit_fm = QFontMetrics(self.dmm_unit)
        self.dmm_unit_w = max(unit_fm.horizontalAdvance(unit), unit_fm.horizontalAdvance("mV"))
        self.dmm_label_w = QFontMetrics(self.dmm_label).horizontalAdvance(dmm_label(mode))
        # Sized from what's actually shown (a mode like VOLT:DC, a value like
        # 1.23457e+06), never less than room for a typical reading. Rounded up
        # to a step, so the width (and the cached case) doesn't change with
        # every digit.
        measured = (
            self.dmm_label_w
            + self.dmm_gap
            + max(dmm_fm.horizontalAdvance(value), dmm_fm.horizontalAdvance(_WIDEST_VALUE))
            + round(10 * factor)
            + self.dmm_unit_w
            + round(24 * factor)
        )
        floor = (
            QFontMetrics(self.dmm_label).horizontalAdvance(dmm_label("ACV"))
            + self.dmm_gap
            + dmm_fm.horizontalAdvance(_WIDEST_VALUE)
            + round(10 * factor)
            + self.dmm_unit_w
            + round(24 * factor)
        )
        step = max(8, round(24 * factor))
        self.dmm_w = max(floor, -(-measured // step) * step)
        self.legend_h = QFontMetrics(self.legend).height()


def _meter_width(lay: _Layout, meter: MeterPart) -> int:
    rows = []
    if meter.cells:
        columns = min(lay.columns, len(meter.cells))
        rows.append(columns * lay.cell_w)
    if meter.dmm is not None:
        rows.append(lay.dmm_w)
    return max(rows, default=0)


def render_instrument(
    meter: MeterPart | None,
    graph: GraphPart | None,
    *,
    scale: float = 1.0,
    look: str = DEFAULT_THEME,
    layout_name: str = DEFAULT_LAYOUT,
    series: SeriesPalette | None = None,
    width: int | None = None,
) -> QImage:
    """Paint one case with whichever parts are given. Null when there's nothing.

    ``width`` fixes the outer width (a graph lining up with something else);
    otherwise the meter sets it, or the graph's own natural width alone.
    """
    pixels = instrument_bgra(meter, graph, scale, look, layout_name, series, width)
    if pixels is None:
        return QImage()
    h, w = pixels.shape[:2]
    return QImage(pixels.data, w, h, pixels.strides[0], QImage.Format.Format_ARGB32).copy()


@lru_cache(maxsize=8)
def instrument_bgra(
    meter: MeterPart | None,
    graph: GraphPart | None,
    scale: float = 1.0,
    look: str = DEFAULT_THEME,
    layout_name: str = DEFAULT_LAYOUT,
    series: SeriesPalette | None = None,
    width: int | None = None,
) -> np.ndarray | None:
    """:func:`render_instrument` as a read-only ``(h, w, 4)`` BGRA array, cached.

    What the overlays composite. Readings arrive a few times a second and frames
    far more often, so most frames find the same parts here and only composite.
    The array is shared between callers: it's marked read-only so none can
    change another's copy.
    """
    pixels = _render_bgra(meter, graph, scale, look, layout_name, series, width)
    if pixels is not None:
        pixels.setflags(write=False)
    return pixels


def _render_bgra(
    meter: MeterPart | None,
    graph: GraphPart | None,
    scale: float,
    look: str,
    layout_name: str,
    series: SeriesPalette | None,
    width: int | None,
) -> np.ndarray | None:
    if meter is not None and meter.dmm is None and not meter.cells:
        meter = None
    if meter is None and graph is None:
        return None
    the_theme = theme(look)
    colours = resolve(the_theme, series or palette())
    factor = max(0.3, scale)
    lay = _Layout(factor, layout(layout_name) == "compact", meter)

    inner_w = _meter_width(lay, meter) if meter is not None else round(_PLOT_W * factor)
    if width is not None:
        inner_w = max(40, width - 2 * lay.pad)
    case_w = inner_w + 2 * lay.pad

    sections: list[tuple[str, int]] = []
    if meter is not None and meter.dmm is not None:
        sections.append(("dmm", lay.dmm_h))
    if meter is not None and meter.cells:
        rows = -(-len(meter.cells) // lay.columns)
        sections.append(("cells", rows * lay.cell_h))
    show_legend = graph is not None and any(graph.legend)
    if graph is not None:
        plot_h = max(20, round(_PLOT_H * factor * max(0.1, graph.scale)))
        legend_h = lay.legend_h + round(2 * factor) if show_legend else 0
        sections.append(("graph", legend_h + plot_h + round(12 * factor)))
    case_h = 2 * lay.pad + sum(h for _, h in sections) + lay.gap * (len(sections) - 1)

    rects: list[tuple[str, QRectF]] = []
    y = float(lay.pad)
    for kind, h in sections:
        rects.append((kind, QRectF(lay.pad, y, inner_w, h)))
        y += h + lay.gap
    chassis = _chassis(
        look,
        case_w,
        case_h,
        tuple((r.x(), r.y(), r.width(), r.height()) for _, r in rects),
        lay.case_r,
        lay.glass_r,
        lay.f,
    )

    image = chassis.copy()
    painter = QPainter(image)
    # The glow is painted on a layer of its own, only if the theme has one.
    glow = None
    glower = None
    if the_theme.glow > 0:
        glow = QImage(case_w, case_h, QImage.Format.Format_ARGB32_Premultiplied)
        glow.fill(Qt.GlobalColor.transparent)
        glower = QPainter(glow)
    for p in (painter, glower):
        if p is not None:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    try:
        for kind, rect in rects:
            if kind == "dmm" and meter is not None and meter.dmm is not None:
                _draw_dmm(painter, glower, the_theme, rect, lay, meter.dmm)
            elif kind == "cells" and meter is not None:
                _draw_cells(painter, glower, the_theme, rect, lay, meter.cells)
            elif kind == "graph" and graph is not None:
                _draw_graph(painter, glower, the_theme, colours, rect, lay, graph, show_legend)
    finally:
        painter.end()
        if glower is not None:
            glower.end()
    pixels = _straight_bgra(image)
    if glow is not None:
        pixels = _add_glow(pixels, glow, the_theme.glow, factor)
    return pixels


@lru_cache(maxsize=16)
def _chassis(
    look: str,
    w: int,
    h: int,
    windows: tuple[tuple[float, float, float, float], ...],
    case_r: int,
    glass_r: int,
    factor: float,
) -> QImage:
    """The case and its glass windows, with nothing on them yet.

    It only changes with the size, the layout or the theme, so it's drawn once
    and reused: the brushed streaks alone are a hundred lines a frame.
    """
    t = theme(look)
    image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    try:
        _case(painter, t, w, h, case_r, factor)
        for x, y, rw, rh in windows:
            _glass(painter, t, QRectF(x, y, rw, rh), glass_r)
    finally:
        painter.end()
    return image


def _case(p: QPainter, t: InstrumentTheme, w: int, h: int, case_r: int, factor: float) -> None:
    shade = QLinearGradient(0, 0, 0, h)
    shade.setColorAt(0.0, QColor(t.bezel[0]))
    shade.setColorAt(0.07, QColor(t.bezel[1]))
    shade.setColorAt(0.5, QColor(t.bezel[2]))
    shade.setColorAt(1.0, QColor(t.bezel[3]))
    outer = QRectF(0.5, 0.5, w - 1, h - 1)
    p.setPen(QPen(QColor(t.edge), max(1.0, 1.2 * factor)))
    p.setBrush(QBrush(shade))
    p.drawRoundedRect(outer, case_r, case_r)
    # Brushed streaks: a fixed pattern of faint lines, so nothing shimmers.
    if t.brushing:
        inset = case_r * 0.6
        for row in range(2, h - 2, 2):
            alpha = (row * 7919 + 13) % (t.brushing + 1)
            if alpha:
                p.setPen(QPen(QColor(255, 255, 255, alpha), 1))
                p.drawLine(QPointF(inset, row), QPointF(w - inset, row))
    # The lit lip.
    p.setPen(QPen(QColor(255, 255, 255, 70), 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(1.5, 1.5, w - 3, h - 3), case_r - 1, case_r - 1)


def _glass(p: QPainter, t: InstrumentTheme, rect: QRectF, radius: int) -> None:
    fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
    fill.setColorAt(0.0, QColor(t.glass[0]))
    fill.setColorAt(0.15, QColor(t.glass[1]))
    fill.setColorAt(1.0, QColor(t.glass[2]))
    p.setPen(QPen(QColor("#000000"), 1))
    p.setBrush(QBrush(fill))
    p.drawRoundedRect(rect, radius, radius)
    # The lit edge under the glass, where the case's surface catches the light.
    p.setPen(QPen(QColor(255, 255, 255, 34), 1))
    p.drawLine(
        QPointF(rect.left() + radius, rect.bottom() + 1),
        QPointF(rect.right() - radius, rect.bottom() + 1),
    )
    sheen = QLinearGradient(0, rect.top(), 0, rect.top() + rect.height() * 0.45)
    sheen.setColorAt(0.0, QColor(255, 255, 255, 16))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    path = QPainterPath()
    path.addRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)
    p.fillPath(path, QBrush(sheen))


def _lit(
    p: QPainter,
    g: QPainter | None,
    t: InstrumentTheme,
    rect: QRectF,
    text: str,
    font: QFont,
    colour: str,
    align: Qt.AlignmentFlag,
) -> None:
    """A 7-segment value: the unlit 8s faintly, the lit digits over them, and glow."""
    p.setFont(font)
    ghost = ghost_of(text)
    if ghost:
        p.setPen(_colour(colour, t.ghost / 255))
        p.drawText(rect, align, ghost)
    p.setPen(QColor(colour))
    p.drawText(rect, align, text)
    if g is not None:
        g.setFont(font)
        g.setPen(QColor(colour))
        g.drawText(rect, align, text)


def _draw_dmm(
    p: QPainter,
    g: QPainter | None,
    t: InstrumentTheme,
    rect: QRectF,
    lay: _Layout,
    dmm: tuple[str, str, str],
) -> None:
    mode, value, unit = dmm
    inner = rect.adjusted(round(12 * lay.f), 0, -round(12 * lay.f), 0)
    p.setFont(lay.dmm_label)
    p.setPen(QColor(t.caption))
    p.drawText(inner, _LEFT, dmm_label(mode))
    # Right-aligned before the unit. The row is sized from the label and value
    # actually shown (see _Layout), so a long reading clears the label.
    value_rect = inner.adjusted(0, 0, -(lay.dmm_unit_w + round(10 * lay.f)), 0)
    _lit(p, g, t, value_rect, value or _PLACEHOLDER, lay.dmm_value, t.dmm, _RIGHT)
    p.setFont(lay.dmm_unit)
    p.setPen(QColor(t.dmm))
    p.drawText(inner, _RIGHT, unit)


def cell_rows(lay: _Layout, top: float) -> tuple[float, float]:
    """Where a readout's caption and value start, for a cell starting at ``top``.

    The value's box starts below the caption's, with a small gap: the 7-segment
    glyphs fill their box to the top, so a box that started inside the caption's
    would print the digits into it (#615). Both fit in ``lay.cell_h``.
    """
    caption_top = top + round(2 * lay.f)
    return caption_top, caption_top + lay.caption_h + round(2 * lay.f)


def _draw_cells(
    p: QPainter,
    g: QPainter | None,
    t: InstrumentTheme,
    rect: QRectF,
    lay: _Layout,
    cells: Sequence[tuple[str, str, str, str]],
) -> None:
    columns = min(lay.columns, len(cells))
    cell_w = rect.width() / columns
    hairline = QPen(QColor(255, 255, 255, 22), 1)
    for i, (caption, value, unit, series_colour) in enumerate(cells):
        col, row = i % columns, i // columns
        x = rect.left() + col * cell_w
        top = rect.top() + row * lay.cell_h
        if col:
            p.setPen(hairline)
            p.drawLine(
                QPointF(x, top + round(5 * lay.f)), QPointF(x, top + lay.cell_h - round(5 * lay.f))
            )
        if row:
            p.setPen(hairline)
            p.drawLine(QPointF(x + 4, top), QPointF(x + cell_w - 4, top))
        colour = t.digits if t.digits is not None else series_colour
        p.setFont(lay.caption)
        p.setPen(QColor(t.caption) if t.mono else QColor(colour).darker(115))
        caption_top, value_top = cell_rows(lay, top)
        p.drawText(
            QRectF(x + lay.cell_pad, caption_top, cell_w, lay.caption_h),
            _TOP_LEFT,
            caption,
        )
        value_rect = QRectF(
            x,
            value_top,
            cell_w - lay.cell_pad - lay.unit_w - round(3 * lay.f),
            lay.value_h,
        )
        _lit(p, g, t, value_rect, value or _PLACEHOLDER, lay.value, colour, _RIGHT)
        p.setFont(lay.unit)
        p.setPen(QColor(colour))
        p.drawText(
            QRectF(x, value_rect.top(), cell_w - lay.cell_pad, value_rect.height() - 3 * lay.f),
            _RIGHT_BOTTOM,
            unit,
        )


def _draw_graph(
    p: QPainter,
    g: QPainter | None,
    t: InstrumentTheme,
    colours: Colours,
    rect: QRectF,
    lay: _Layout,
    graph: GraphPart,
    show_legend: bool,
) -> None:
    inner = rect.adjusted(round(6 * lay.f), round(6 * lay.f), -round(6 * lay.f), -round(6 * lay.f))
    line_colours = (colours.voltage, colours.current, colours.power)
    styles = line_styles(t.mono)
    if show_legend:
        p.setFont(lay.legend)
        metrics = QFontMetrics(lay.legend)
        x = inner.left()
        for colour, text, (_, _, alpha) in zip(line_colours, graph.legend, styles, strict=True):
            p.setPen(_colour(colour, alpha))
            p.drawText(QRectF(x, inner.top(), inner.width(), lay.legend_h), _TOP_LEFT, text)
            x += metrics.horizontalAdvance(text) + round(12 * lay.f)
        inner.setTop(inner.top() + lay.legend_h + round(2 * lay.f))
    plot = inner
    grid_colour = _colour(t.grid[0], t.grid[1] / 255)
    p.setPen(QPen(grid_colour, 1))
    for i in range(1, 4):
        y = plot.top() + plot.height() * i / 4
        p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
    for i in range(1, 6):
        x = plot.left() + plot.width() * i / 6
        p.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))

    def polygon(points: Sequence[tuple[float, float]]) -> QPolygonF:
        return QPolygonF(
            [
                QPointF(plot.left() + px * plot.width(), plot.bottom() - py * plot.height())
                for px, py in points
            ]
        )

    if graph.waiting:
        p.setFont(lay.legend)
        p.setPen(QColor(t.caption))
        p.drawText(plot, Qt.AlignmentFlag.AlignCenter, WAITING)
    line_w = max(1.0, 1.8 * lay.f)
    if len(graph.reference) >= 2:
        p.setPen(QPen(QColor(t.caption), max(1.0, 1.4 * lay.f), Qt.PenStyle.DashLine))
        p.drawPolyline(polygon(graph.reference))
    for colour, line, (width, dash, alpha) in zip(line_colours, graph.lines, styles, strict=True):
        if len(line) < 2:
            continue
        # A dashed line gets flat caps: round ones would eat its gaps, and the
        # gaps are what let a line underneath show through (#612). Its glow
        # follows the same dashes, scaled to the wider glow pen, for the same reason.
        cap = Qt.PenCapStyle.FlatCap if dash else Qt.PenCapStyle.RoundCap
        pen = QPen(_colour(colour, alpha), line_w * width)
        pen.setCapStyle(cap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if dash:
            pen.setDashPattern(list(dash))
        p.setPen(pen)
        shape = polygon(line)
        p.drawPolyline(shape)
        if g is not None:
            glow = QPen(_colour(colour, alpha), line_w * width * _GLOW_WIDTH)
            glow.setCapStyle(cap)
            if dash:
                glow.setDashPattern([d / _GLOW_WIDTH for d in dash])
            g.setPen(glow)
            g.drawPolyline(shape)


def _straight_bgra(image: QImage) -> np.ndarray:
    """An image's pixels as a ``(h, w, 4)`` BGRA array, colours not premultiplied."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    h, w = image.height(), image.width()
    rows = np.frombuffer(image.constBits(), dtype=np.uint8).reshape((h, image.bytesPerLine()))
    return rows[:, : w * 4].reshape((h, w, 4)).copy()


def _premultiplied_bgra(image: QImage) -> np.ndarray:
    """A premultiplied image's own bytes, as they are: colour already times alpha."""
    h, w = image.height(), image.width()
    rows = np.frombuffer(image.constBits(), dtype=np.uint8).reshape((h, image.bytesPerLine()))
    return rows[:, : w * 4].reshape((h, w, 4))


def _add_glow(base: np.ndarray, glow: QImage, strength: float, factor: float) -> np.ndarray:
    """Blur the glow layer and screen it over ``base`` (BGRA, straight colours).

    The layer is blurred premultiplied, so a halo's colour fades with its alpha
    exactly once. At half size: a glow is soft by nature, and it's a quarter of
    the work. The case's own alpha is kept, so the glow never spills past it.
    """
    halo = _premultiplied_bgra(glow)
    h, w = halo.shape[:2]
    small = cv2.resize(halo, (max(1, w // 2), max(1, h // 2)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), max(0.5, 1.75 * factor))
    halo = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    # Screen blend: brightens toward the glow's colour, never past white.
    # OpenCV's 8-bit maths saturates, so nothing needs widening.
    lift = cv2.convertScaleAbs(halo[:, :, :3], alpha=min(1.5, strength))
    inverse = cv2.multiply(cv2.bitwise_not(base[:, :, :3]), cv2.bitwise_not(lift), scale=1 / 255.0)
    out = np.empty_like(base)
    out[:, :, :3] = cv2.bitwise_not(inverse)
    out[:, :, 3] = base[:, :, 3]
    return out


def trend_legend(readouts_shown: bool, look: str) -> str:
    """The trend's legend inside the one case: see ``graph_part``.

    Beside the PSU readouts the values are already on show, so the legend only
    names the lines, and only where they share a colour. With no readouts (a
    DMM-only meter) the trend carries the values itself.
    """
    if not readouts_shown:
        return "values"
    return "labels" if theme(look).mono else "none"


def draw_instrument_overlay(
    frame: np.ndarray,
    readout,
    samples: Sequence,
    meter_config,
    graph_config,
    *,
    colours: SeriesPalette | None = None,
    reference: Sequence[tuple[float, float]] = (),
) -> np.ndarray:
    """The meter and the trend in one case, in the meter's corner (#611).

    For when both overlays are on and share a corner. The readouts carry the
    values, so the trend's legend only names its lines, and only in a
    one-colour theme where the lines need telling apart. The case takes the
    meter's size, opacity and theme; the graph keeps its own history length and
    its size sets the plot's height.
    """
    from benchhud.overlay.graph import build_graph_model, graph_part
    from benchhud.overlay.telemetry import (
        auto_scale,
        blit_rgba,
        build_model,
        meter_part,
    )

    model = build_model(readout, meter_config, colours)
    base = auto_scale(frame.shape[1])
    scale = base * max(0.1, meter_config.scale)
    graph_scale = max(0.1, graph_config.scale) / max(0.1, meter_config.scale)
    trend = build_graph_model(samples, graph_config.window_seconds, reference)
    legend = trend_legend(bool(model.cells), meter_config.theme)
    pixels = instrument_bgra(
        meter_part(model) if not model.is_empty else None,
        graph_part(trend, graph_scale, legend=legend),
        scale,
        meter_config.theme,
        meter_config.layout,
        colours,
    )
    if pixels is None:
        return frame
    margin = max(4, round(16 * scale))
    return blit_rgba(frame, pixels, meter_config.corner, margin, opacity=meter_config.opacity)
