"""Burn the live power/DMM readings into the composited (streamed) frame.

benchhud composites scope+thermal to a virtual camera; this adds an on-stream
copy of the meter dock's readout so viewers see the numbers the operator sees on
the panel. It is the *only* thing that reaches the composite besides the video —
and it is PII-free by nature (electrical readings). The customer/ticket fields
never composite; see :mod:`benchhud.tickets`.

Three layers, split so the logic is testable without a display:

* :func:`build_model` — pure: turn a :class:`MeterReadout` (the meter's formatted
  strings) + config into what to draw. No Qt.
* :func:`render_overlay_image` — Qt: paint the readout as the themed instrument
  (:mod:`benchhud.overlay.instrument`, #611) with the bundled DSEG 7-segment
  digits. cv2 5.x has no freetype, so the digits come from Qt's font stack, not
  ``cv2.putText``.
* :func:`blit_rgba` — pure numpy: alpha-composite the image onto the BGR frame.

:func:`draw_telemetry_overlay` chains them; a hidden/empty readout returns the
frame untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
from PySide6.QtGui import QImage

from benchhud.config import TelemetryOverlayConfig
from benchhud.overlay.instrument_theme import DEFAULT_LAYOUT, DEFAULT_THEME
from benchhud.palette import SeriesPalette, palette

_PLACEHOLDER = "—"


@dataclass(frozen=True)
class MeterReadout:
    """The meter's already-formatted strings, as the PowerPanel displays them.

    Sourced from the panel's own accessors so the overlay is exact parity with
    the dock — no duplicated number formatting, no separate peak-hold state.
    """

    voltage: str = _PLACEHOLDER
    current: str = _PLACEHOLDER
    power: str = _PLACEHOLDER
    max_current: str = _PLACEHOLDER
    dmm_mode: str = "DMM"
    dmm_value: str = _PLACEHOLDER
    dmm_unit: str = ""


@dataclass(frozen=True)
class _Cell:
    caption: str
    value: str
    colour: str  # the quantity's series colour; a one-colour theme paints over it
    unit: str = ""


@dataclass(frozen=True)
class OverlayModel:
    """What :func:`render_overlay_image` draws: an optional DMM line + PSU cells."""

    dmm: tuple[str, str, str] | None  # (mode, value, unit)
    cells: tuple[_Cell, ...]

    @property
    def is_empty(self) -> bool:
        return self.dmm is None and not self.cells


def build_model(
    readout: MeterReadout,
    config: TelemetryOverlayConfig,
    colours: SeriesPalette | None = None,
) -> OverlayModel:
    """Decide what to show from the readout + which sections are enabled (pure)."""
    colours = colours or palette()
    dmm = (readout.dmm_mode, readout.dmm_value, readout.dmm_unit) if config.show_dmm else None
    cells: tuple[_Cell, ...] = ()
    if config.show_psu:
        cells = (
            _Cell("VOLTAGE", readout.voltage, colours.voltage, "V"),
            _Cell("CURRENT", readout.current, colours.current, "A"),
            _Cell("POWER", readout.power, colours.power, "W"),
            _Cell("MAX CURRENT", readout.max_current, colours.max_current, "A"),
        )
    return OverlayModel(dmm=dmm, cells=cells)


# --- rendering (Qt) ------------------------------------------------------

#: How far toward white the meter *dock's* cells are mixed (and the browser
#: pages' legacy cell colours). Pale enough that the dark LCD digits keep their
#: contrast, strong enough that the four cells read apart.
CELL_TINT = 0.6


#: Frame width the base sizes are tuned for. The readout scales relative to
#: this, so it reads the same on a 960-wide preview as on a 1920 scope feed
#: instead of being fixed-size and looking tiny (or enormous) as the feed changes.
_REFERENCE_WIDTH = 1280


def auto_scale(frame_width: int) -> float:
    """Scale factor for a frame of this width, clamped to sane extremes."""
    if frame_width <= 0:
        return 1.0
    return min(2.5, max(0.5, frame_width / _REFERENCE_WIDTH))


def meter_part(model: OverlayModel):
    """The model as the instrument's meter half (#611)."""
    from benchhud.overlay.instrument import MeterPart

    return MeterPart(
        dmm=model.dmm,
        cells=tuple((c.caption, c.value, c.unit, c.colour) for c in model.cells),
    )


def render_overlay_image(
    model: OverlayModel,
    scale: float = 1.0,
    *,
    look: str = DEFAULT_THEME,
    layout: str = DEFAULT_LAYOUT,
) -> QImage:
    """Paint the readout to an ARGB image (transparent where there's no case).

    The themed instrument (#611): ``look`` and ``layout`` are
    ``[telemetry_overlay] theme`` and ``layout``.
    """
    if model.is_empty:
        return QImage()
    from benchhud.overlay.instrument import render_instrument

    return render_instrument(meter_part(model), None, scale=scale, look=look, layout_name=layout)


def _qimage_to_bgra(image: QImage) -> np.ndarray:
    """Copy an ARGB32 QImage into an ``(h, w, 4)`` BGRA uint8 array."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    height, width = image.height(), image.width()
    buffer = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
        (height, image.bytesPerLine())
    )
    # ARGB32 is 0xAARRGGBB; little-endian byte order is B,G,R,A — already BGRA.
    return buffer[:, : width * 4].reshape((height, width, 4)).copy()


# --- compositing (pure numpy) --------------------------------------------


def _corner_origin(corner: str, fw: int, fh: int, ow: int, oh: int, margin: int) -> tuple[int, int]:
    x = fw - ow - margin if "right" in corner else margin
    y = fh - oh - margin if "bottom" in corner else margin
    return max(0, min(x, fw - ow)), max(0, min(y, fh - oh))


def blit_rgba(
    frame: np.ndarray,
    overlay: np.ndarray,
    corner: str = "bottom-left",
    margin: int = 16,
    opacity: float = 1.0,
    *,
    stack: int = 0,
) -> np.ndarray:
    """Alpha-composite a BGRA ``overlay`` onto a BGR ``frame`` at ``corner``.

    ``stack`` moves the overlay that many pixels further from the corner's
    top or bottom edge, so two overlays can share a corner without covering
    each other.

    ``opacity`` scales the overlay's own alpha, so the readout can sit lightly
    over the board instead of hiding it. Returns a new frame; the input is left
    untouched. An overlay larger than the frame is cropped rather than refused,
    so the HUD never crashes on a tiny preview.
    """
    fh, fw = frame.shape[:2]
    oh, ow = overlay.shape[:2]
    oh, ow = min(oh, fh), min(ow, fw)
    if oh <= 0 or ow <= 0:
        return frame
    overlay = overlay[:oh, :ow]
    x, y = _corner_origin(corner, fw, fh, ow, oh, margin)
    if stack:
        y = y - stack if "bottom" in corner else y + stack
        y = max(0, min(y, fh - oh))

    out = frame.copy()
    roi = out[y : y + oh, x : x + ow].astype(np.float32)
    color = overlay[:, :, :3].astype(np.float32)
    alpha = overlay[:, :, 3:4].astype(np.float32) / 255.0
    alpha = alpha * min(1.0, max(0.0, opacity))
    out[y : y + oh, x : x + ow] = (color * alpha + roi * (1.0 - alpha)).astype(np.uint8)
    return out


def draw_telemetry_overlay(
    frame: np.ndarray,
    readout: MeterReadout,
    config: TelemetryOverlayConfig,
) -> np.ndarray:
    """Render the readout and composite it onto ``frame`` (frame unchanged if hidden).

    The readout is sized relative to the frame (see :func:`auto_scale`) and then
    by the operator's own ``scale``, so it stays legible whatever the feed is.
    """
    return draw_telemetry_overlay_sized(frame, readout, config)[0]


class Footprint(NamedTuple):
    """The space a drawn overlay takes up: its width, its height plus margin, and
    that margin (its inset from the frame edges). All 0 when nothing was drawn.
    """

    width: int
    height: int
    margin: int = 0


def draw_telemetry_overlay_sized(
    frame: np.ndarray,
    readout: MeterReadout,
    config: TelemetryOverlayConfig,
    colours: SeriesPalette | None = None,
) -> tuple[np.ndarray, Footprint]:
    """:func:`draw_telemetry_overlay`, plus the space the readout took up.

    Another overlay in the same corner stacks past the height and matches the
    width, so the two line up as one instrument (#196).
    """
    model = build_model(readout, config, colours)
    if model.is_empty:
        return frame, Footprint(0, 0)
    from benchhud.overlay.instrument import instrument_bgra

    scale = auto_scale(frame.shape[1]) * max(0.1, config.scale)
    pixels = instrument_bgra(meter_part(model), None, scale, config.theme, config.layout)
    if pixels is None:
        return frame, Footprint(0, 0)
    height, width = pixels.shape[:2]
    margin = max(4, round(16 * scale))
    out = blit_rgba(frame, pixels, config.corner, margin, opacity=config.opacity)
    return out, Footprint(min(width, frame.shape[1]), min(height, frame.shape[0]) + margin, margin)
