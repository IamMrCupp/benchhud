"""On-stream power graph: model (pure), rendering, stacking beside the meter."""

from __future__ import annotations

import numpy as np

from benchhud.config import Config, GraphOverlayConfig, TelemetryOverlayConfig
from benchhud.instruments.power_history import PowerSample
from benchhud.overlay.graph import build_graph_model, draw_graph_overlay, render_graph_image
from benchhud.overlay.telemetry import blit_rgba


def _samples(n: int = 20, dt: float = 1.0) -> list[PowerSample]:
    return [PowerSample(t=i * dt, voltage=5.0, current=0.1 + 0.01 * i) for i in range(n)]


def _frame(h: int = 720, w: int = 1280) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


def test_model_is_empty_without_enough_history():
    assert build_graph_model([], 60).is_empty
    assert build_graph_model(_samples(1), 60).is_empty


def test_latest_values_feed_the_legend():
    model = build_graph_model(_samples(5), 60)
    v, a, w = model.latest
    assert (v, round(a, 3)) == (5.0, 0.14)
    assert round(w, 3) == 0.7


def test_each_series_is_scaled_to_its_own_range():
    """A small current trace must not be flattened by the voltage (per-series ranges)."""
    model = build_graph_model(_samples(20), 60)
    _v_line, a_line, _w_line = model.lines
    ys = [y for _x, y in a_line]
    assert max(ys) == 1.0  # the current fills its own panel height
    assert min(ys) > 0.3  # anchored at zero: 0.10 A of 0.29 A peak


def test_flat_series_draws_along_the_floor():
    flat = [PowerSample(t=float(i), voltage=0.0, current=0.0) for i in range(5)]
    model = build_graph_model(flat, 60)
    assert all(y == 0.0 for _x, y in model.lines[0])


def test_only_the_recent_window_is_drawn_and_now_is_the_right_edge():
    model = build_graph_model(_samples(100), 30)
    xs = [x for x, _y in model.lines[0]]
    assert len(xs) == 31  # t = 69..99 inclusive
    assert xs[-1] == 1.0
    assert xs[0] >= 0.0


def test_short_history_starts_partway_rather_than_stretching():
    model = build_graph_model(_samples(10), 60)
    xs = [x for x, _y in model.lines[0]]
    assert xs[0] > 0.8  # 9 s of history in a 60 s window


def test_render_produces_a_panel(qtbot):
    image = render_graph_image(build_graph_model(_samples(), 60))
    assert not image.isNull()
    assert image.width() > image.height() > 0


def test_draw_changes_the_frame_in_the_configured_corner(qtbot):
    frame = _frame()
    out = draw_graph_overlay(frame, _samples(), GraphOverlayConfig(corner="bottom-right"))
    assert out is not frame
    changed = np.argwhere(out.any(axis=2))
    assert changed[:, 1].min() > frame.shape[1] // 2  # right half
    assert changed[:, 0].min() > frame.shape[0] // 2  # bottom half


def test_enabled_graph_with_no_readings_still_draws_its_panel(qtbot):
    """#187: no PSU on the bench must not make an enabled overlay invisible."""
    frame = _frame()
    out = draw_graph_overlay(frame, [], GraphOverlayConfig(corner="bottom-right"))
    assert out is not frame
    assert out.any()


def test_empty_model_has_no_values_yet():
    model = build_graph_model([], 60)
    assert model.is_empty
    assert model.latest is None


def test_placeholder_matches_the_meter_overlay():
    from benchhud.overlay.graph import _format

    assert _format(None, "V") == "—"
    assert _format(5.0, "V") == "5.00 V"
    assert _format(0.1234, "A") == "0.123 A"


def test_empty_panel_renders(qtbot):
    image = render_graph_image(build_graph_model([], 60))
    assert not image.isNull()
    assert image.width() > image.height() > 0


def test_stack_moves_an_overlay_off_its_corner_edge():
    frame = _frame(200, 200)
    patch = np.full((20, 20, 4), 255, dtype=np.uint8)
    base = blit_rgba(frame, patch, "bottom-left", 0)
    stacked = blit_rgba(frame, patch, "bottom-left", 0, stack=50)
    assert base[199, 0].any() and not stacked[199, 0].any()
    assert stacked[149, 0].any()
    top = blit_rgba(frame, patch, "top-left", 0, stack=50)
    assert top[50, 0].any() and not top[0, 0].any()


def _painted(frame: np.ndarray) -> tuple[int, int, int, int]:
    """The painted area's first and last row and column."""
    where = np.argwhere(frame.any(axis=2))
    return (
        int(where[:, 0].min()),
        int(where[:, 0].max()),
        int(where[:, 1].min()),
        int(where[:, 1].max()),
    )


def _window(qtbot, meter_corner: str | None, graph_corner: str | None, graph_scale: float = 1.0):
    from benchhud.shell.main_window import MainWindow

    config = Config()
    if meter_corner:
        config.telemetry_overlay = TelemetryOverlayConfig(enabled=True, corner=meter_corner)
    if graph_corner:
        config.graph_overlay = GraphOverlayConfig(
            enabled=True, corner=graph_corner, opacity=1.0, scale=graph_scale
        )
    window = MainWindow(config)
    qtbot.addWidget(window)
    for s in _samples():
        window.power_panel.chart.add_reading(s.voltage, s.current, s.t)
    return window


def test_a_shared_corner_draws_one_instrument(qtbot):
    """#611: meter and graph in one corner are one case, the meter's width, with
    no gap between the readouts and the trend."""
    for corner in ("bottom-left", "top-right"):
        both = _window(qtbot, corner, corner)._apply_overlays(_frame())
        meter = _window(qtbot, corner, None)._apply_overlays(_frame())
        b_top, b_bottom, b_left, b_right = _painted(both)
        m_top, m_bottom, m_left, m_right = _painted(meter)
        assert (b_left, b_right) == (m_left, m_right), corner
        assert b_bottom - b_top > m_bottom - m_top, corner  # the trend added height
        rows = both[b_top : b_bottom + 1, b_left : b_right + 1].any(axis=(1, 2))
        assert rows.all(), corner  # one case: no empty row splits it in two


def test_the_graph_size_sets_the_trend_height_in_a_shared_corner(qtbot):
    short = _window(qtbot, "bottom-left", "bottom-left", 0.6)._apply_overlays(_frame())
    tall = _window(qtbot, "bottom-left", "bottom-left", 1.4)._apply_overlays(_frame())
    s_top, s_bottom, s_left, s_right = _painted(short)
    t_top, t_bottom, t_left, t_right = _painted(tall)
    assert (s_left, s_right) == (t_left, t_right)  # the meter sets the width
    assert t_bottom - t_top > s_bottom - s_top


def test_apart_the_meter_and_graph_are_each_their_own_case(qtbot):
    out = _window(qtbot, "bottom-left", "top-right")._apply_overlays(_frame())
    left = out[:, : out.shape[1] // 2]
    right = out[:, out.shape[1] // 2 :]
    assert left[out.shape[0] // 2 :].any() and not left[: out.shape[0] // 2].any()
    assert right[: out.shape[0] // 2].any() and not right[out.shape[0] // 2 :].any()


def test_a_fixed_width_sets_the_panel_width():
    model = build_graph_model(_samples(), 60)
    assert render_graph_image(model, width=272).width() == 272
    assert render_graph_image(model, width=500).width() == 500
    natural = render_graph_image(model).width()  # on its own: its natural size
    assert 300 < natural < 420
    assert render_graph_image(model, 2.0).width() > natural


def test_graph_overlay_config_round_trips():
    config = Config.from_dict(
        {"graph_overlay": {"enabled": True, "corner": "top-right", "window_seconds": 30.0}}
    )
    assert config.graph_overlay.enabled
    assert config.graph_overlay.corner == "top-right"
    assert config.graph_overlay.window_seconds == 30.0
    assert not Config().graph_overlay.enabled  # off by default
