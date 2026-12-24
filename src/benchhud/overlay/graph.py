"""Burn the live V/A/W power trend into the composited (streamed) frame.

The meter dock's trend chart only exists in Qt, so OBS never saw it. This
paints an on-stream copy that goes through the same single point as the meter
readout (``MainWindow._show_composite``), so the preview and the virtual camera
stay identical. It's PII-free by nature: electrical readings only.

Layered like :mod:`benchhud.overlay.telemetry`:

* :func:`build_graph_model`: pure. It turns :class:`PowerSample` history into
  normalised polylines plus the latest values for the legend. No Qt.
* :func:`render_graph_image`: Qt. It paints the panel to an ARGB image.
* :func:`~benchhud.overlay.telemetry.blit_rgba`: composites it onto the frame.

**Each line gets its own vertical range.** The dock plots V, A and W on one
shared axis, which is fine up close, but at stream size a 0.2 A trace next to a
5 V one is a flat line, and the current trace is usually the one worth
watching (a short pulling current). The legend carries the live value of each
series, so the absolute numbers stay on screen.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PySide6.QtGui import QImage

from benchhud.config import GraphOverlayConfig
from benchhud.instruments.power_history import PowerSample
from benchhud.overlay.instrument_theme import DEFAULT_THEME
from benchhud.overlay.telemetry import _qimage_to_bgra, auto_scale, blit_rgba
from benchhud.palette import SeriesPalette

#: (legend label, unit), in the dock chart's order: voltage, current, power.
SERIES = (("V", "V"), ("A", "A"), ("W", "W"))


@dataclass(frozen=True)
class GraphModel:
    """What to draw: one polyline per series in unit coordinates, plus live values.

    Each polyline is ``[(x, y), …]`` with x in 0..1 across the time window and
    y in 0..1 bottom-to-top within that series' own range.
    """

    lines: tuple[tuple[tuple[float, float], ...], ...]
    latest: tuple[float, float, float] | None  # V, A, W; None before the first reading
    window_seconds: float
    #: The known-good power-on curve (#263), on the *current* trace's scale.
    reference: tuple[tuple[float, float], ...] = ()

    @property
    def is_empty(self) -> bool:
        return not any(len(line) >= 2 for line in self.lines)


def _normalise(values: np.ndarray) -> np.ndarray:
    low, high = float(values.min()), float(values.max())
    low = min(low, 0.0)  # anchor at zero, so a steady 5 V sits high, not mid-panel
    span = high - low
    if span <= 1e-9:
        return np.zeros_like(values)
    return (values - low) / span


def build_graph_model(
    samples: Sequence[PowerSample],
    window_seconds: float,
    reference: Sequence[tuple[float, float]] = (),
) -> GraphModel:
    """Turn the most recent ``window_seconds`` of history into polylines (pure).

    ``reference`` is a known-good current curve as (time, amps) on the samples'
    clock (#263). It shares the current trace's scale, so a board that stalls
    below it reads as below it.
    """
    window = max(1.0, window_seconds)
    if not samples:
        return GraphModel(lines=((), (), ()), latest=None, window_seconds=window)
    t_latest = samples[-1].t
    recent = [s for s in samples if s.t >= t_latest - window]
    last = samples[-1]
    latest = (last.voltage, last.current, last.power)
    if len(recent) < 2:
        return GraphModel(lines=((), (), ()), latest=latest, window_seconds=window)

    t = np.array([s.t for s in recent], dtype=np.float64)
    # Right edge is "now". Early on, less history than the window just starts
    # partway across instead of being stretched to fill it.
    x = (t - (t_latest - window)) / window
    columns = (
        np.array([s.voltage for s in recent], dtype=np.float64),
        np.array([s.current for s in recent], dtype=np.float64),
        np.array([s.power for s in recent], dtype=np.float64),
    )
    start = t_latest - window
    ref = [(t, a) for t, a in reference if start <= t <= t_latest]
    if len(ref) < 2:
        lines = tuple(
            tuple(zip(x.tolist(), _normalise(values).tolist(), strict=True)) for values in columns
        )
        return GraphModel(lines=lines, latest=latest, window_seconds=window)
    # Normalise the current and the good curve together: one scale for both.
    ref_amps = np.array([a for _, a in ref], dtype=np.float64)
    both = _normalise(np.concatenate([columns[1], ref_amps]))
    current, ref_y = both[: len(columns[1])], both[len(columns[1]) :]
    normalised = (_normalise(columns[0]), current, _normalise(columns[2]))
    lines = tuple(tuple(zip(x.tolist(), values.tolist(), strict=True)) for values in normalised)
    ref_x = [(t - start) / window for t, _ in ref]
    reference_line = tuple(zip(ref_x, ref_y.tolist(), strict=True))
    return GraphModel(lines=lines, latest=latest, window_seconds=window, reference=reference_line)


# --- rendering (Qt) ------------------------------------------------------


def _format(value: float | None, unit: str) -> str:
    if value is None:
        return "—"  # the meter overlay's placeholder, so the two read the same
    return f"{value:.3f} {unit}" if unit == "A" else f"{value:.2f} {unit}"


#: Shown in the plot until there's enough history to draw a line. An enabled
#: overlay always draws its panel, like the meter's "—" cells, so the operator
#: can see it's on (#187).
WAITING = "waiting for readings"


def _legend_texts(latest: tuple[float, float, float] | None) -> list[str]:
    values = latest or (None, None, None)
    return [
        f"{label} {_format(value, unit)}"
        for (label, unit), value in zip(SERIES, values, strict=True)
    ]


def graph_part(model: GraphModel, scale: float = 1.0, *, legend: str = "values"):
    """The model as the instrument's trend half (#611).

    ``legend`` is ``"values"`` (each line's letter and live value, for the graph
    on its own), ``"labels"`` (letters only, beside a readout that already shows
    the values) or ``"none"``.
    """
    from benchhud.overlay.instrument import GraphPart

    if legend == "values":
        texts = tuple(_legend_texts(model.latest))
    elif legend == "labels":
        texts = tuple(label for label, _ in SERIES)
    else:
        texts = ("",) * len(SERIES)
    return GraphPart(
        lines=model.lines,
        reference=model.reference,
        legend=texts,
        waiting=model.is_empty,
        scale=scale,
    )


def render_graph_image(
    model: GraphModel,
    scale: float = 1.0,
    colours: SeriesPalette | None = None,
    *,
    width: int | None = None,
    look: str = DEFAULT_THEME,
) -> QImage:
    """Paint the trend in its own instrument case (#611). With no history it's an
    empty, labelled case.

    ``width`` fixes the case's outer width; the plot stretches to fill it.
    Height always follows ``scale``.
    """
    from benchhud.overlay.instrument import render_instrument

    return render_instrument(
        None, graph_part(model), scale=scale, look=look, series=colours, width=width
    )


def draw_graph_overlay(
    frame: np.ndarray,
    samples: Sequence[PowerSample],
    config: GraphOverlayConfig,
    *,
    stack: int = 0,
    width: int | None = None,
    margin: int | None = None,
    colours: SeriesPalette | None = None,
    reference: Sequence[tuple[float, float]] = (),
    look: str = DEFAULT_THEME,
) -> np.ndarray:
    """Render the trend and composite it onto ``frame``.

    Always draws when called (the caller checks ``enabled``). With no readings
    it's an empty panel with "—" values, so an enabled overlay is never invisible.

    ``stack`` pushes the panel that many pixels away from its corner's
    horizontal edge, so it can sit above or below the meter readout in the same
    corner instead of covering it. ``width`` and ``margin``, when stacked, are
    the readout's, so the two panels share both edges instead of the graph
    sticking out (#196).
    """
    model = build_graph_model(samples, config.window_seconds, reference)
    scale = auto_scale(frame.shape[1]) * max(0.1, config.scale)
    image = render_graph_image(model, scale, colours, width=width, look=look)
    if image.isNull():
        return frame
    if margin is None:
        margin = max(4, round(16 * scale))
    return blit_rgba(
        frame, _qimage_to_bgra(image), config.corner, margin, opacity=config.opacity, stack=stack
    )
