"""The central composite view and the window's compose path."""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt

from benchhud.shell.composite_view import CompositeView
from benchhud.shell.main_window import MainWindow


def _scope(width: int = 64, height: int = 48) -> np.ndarray:
    return np.full((height, width, 3), 40, dtype=np.uint8)


def _temps(width: int = 32, height: int = 24) -> np.ndarray:
    return np.linspace(20.0, 90.0, width * height, dtype=np.float32).reshape(height, width)


def test_view_starts_empty_and_accepts_a_frame(qtbot):
    view = CompositeView()
    qtbot.addWidget(view)
    assert not view.has_frame
    view.show_frame(_scope())
    assert view.has_frame


def test_view_ignores_none(qtbot):
    view = CompositeView()
    qtbot.addWidget(view)
    view.show_frame(None)
    assert not view.has_frame


def test_view_survives_resize(qtbot):
    view = CompositeView()
    qtbot.addWidget(view)
    view.show_frame(_scope())
    view.resize(300, 200)
    assert view.has_frame


@pytest.fixture
def window(qtbot, tmp_path):
    from benchhud.jobs.store import JobStore

    win = MainWindow(job_store=JobStore(tmp_path / "jobs.db"))
    qtbot.addWidget(win)
    return win


def test_no_feeds_leaves_the_placeholder(window):
    window.render_composite()
    assert not window.composite_view.has_frame


def test_scope_only_renders(window):
    window.scope_panel.update_frame(_scope())
    window.render_composite()
    assert window.composite_view.has_frame


def test_thermal_only_renders(window):
    window.thermal_panel.update_temps(_temps())
    window.render_composite()
    assert window.composite_view.has_frame


def test_both_feeds_compose(window):
    window.scope_panel.update_frame(_scope())
    window.thermal_panel.update_temps(_temps())
    window.render_composite()
    assert window.composite_view.has_frame


def test_a_control_change_re_renders(window):
    """The overlay controls drive the central view — not just the config file."""
    window.scope_panel.update_frame(_scope())
    window.thermal_panel.update_temps(_temps())
    window.controls_panel.alpha_slider.setValue(90)
    assert window.composite_view.has_frame


def test_demo_mode_fills_the_centre(window):
    window.set_demo_mode(True)
    window._demo_tick()
    assert window.composite_view.has_frame
    window.set_demo_mode(False)


# --- drawn on the GPU (#590) ----------------------------------------------------


def test_no_gpu_on_the_offscreen_platform() -> None:
    """Tests and CI keep the QLabel path: offscreen Qt has no OpenGL to draw with."""
    from benchhud.shell import composite_view

    assert composite_view._probe_gpu() is False


def test_the_environment_can_turn_the_gpu_view_off(monkeypatch) -> None:
    from benchhud.shell import composite_view

    monkeypatch.setenv(composite_view.GPU_ENV, "0")
    assert composite_view._probe_gpu() is False


@pytest.fixture
def gpu_view(qtbot):
    view = CompositeView(gpu=True)
    qtbot.addWidget(view)
    view.resize(640, 480)
    view.show()
    qtbot.waitExposed(view)
    return view


def test_the_gpu_picture_is_fitted_and_centred(gpu_view):
    """The bars either side are the view's own themed background, as before."""
    gpu_view.show_frame(np.zeros((540, 960, 3), dtype=np.uint8))

    assert gpu_view.draws_on_gpu
    rect = gpu_view._gpu.geometry()
    assert (rect.width(), rect.height()) == (640, 360)
    assert (rect.x(), rect.y()) == (0, 60)
    assert gpu_view._label.text() == ""  # the placeholder went with the first frame


def test_the_gpu_picture_follows_a_resize(gpu_view):
    gpu_view.show_frame(np.zeros((540, 960, 3), dtype=np.uint8))
    gpu_view.resize(400, 400)

    rect = gpu_view._gpu.geometry()
    assert (rect.width(), rect.height()) == (400, 225)
    assert rect.y() == (400 - 225) // 2


def test_clicks_on_the_gpu_picture_map_to_frame_pixels(gpu_view):
    gpu_view.show_frame(np.zeros((720, 1280, 3), dtype=np.uint8))
    rect = gpu_view._gpu.geometry()

    x, y = gpu_view.frame_point(QPointF(rect.x() + rect.width() / 2, rect.y() + rect.height() / 4))

    assert x == pytest.approx(640, abs=3) and y == pytest.approx(180, abs=3)
    assert gpu_view.frame_point(QPointF(5, 1)) is None  # the bar above the picture


def test_a_click_reaches_the_view_through_the_gpu_picture(gpu_view, qtbot):
    gpu_view.show_frame(np.zeros((360, 640, 3), dtype=np.uint8))
    got = []
    gpu_view.clicked.connect(lambda x, y: got.append((x, y)))

    qtbot.mouseClick(gpu_view, Qt.MouseButton.LeftButton, pos=gpu_view.rect().center())

    assert got and got[0][0] == pytest.approx(320, abs=3)


def test_a_big_frame_is_halved_before_the_gpu_shrinks_it() -> None:
    """Bilinear skips pixels past 2x; halving first keeps it an average."""
    from benchhud.shell.composite_view import _shrunk_for

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert _shrunk_for(frame, (400, 225)).shape[:2] == (270, 480)  # 1080 -> 540 -> 270
    assert _shrunk_for(frame, (1329, 748)) is frame  # under 2x: left to the GPU
