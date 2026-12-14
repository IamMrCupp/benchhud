"""Tests for the BGR→QImage helper and the scope panel."""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

from benchhud.capture.frame_source import SyntheticFrameSource
from benchhud.shell.composite_view import CompositeView
from benchhud.shell.panels.scope import ScopePanel
from benchhud.shell.qt_image import bgr_to_fitted_pixmap, bgr_to_qimage, fitted_size


def test_bgr_to_qimage_dimensions_and_format() -> None:
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    image = bgr_to_qimage(frame)
    assert image.width() == 64
    assert image.height() == 48
    assert image.format() == QImage.Format.Format_BGR888  # no channel swap (#347)


def test_bgr_to_qimage_keeps_colours_right() -> None:
    frame = np.zeros((2, 2, 3), dtype=np.uint8)
    frame[:, :, 0] = 255  # pure blue in BGR
    image = bgr_to_qimage(frame)
    color = image.pixelColor(0, 0)
    assert (color.red(), color.green(), color.blue()) == (0, 0, 255)


def test_bgr_to_qimage_rejects_bad_shape() -> None:
    with pytest.raises(ValueError, match="BGR frame"):
        bgr_to_qimage(np.zeros((10, 10), dtype=np.uint8))


def test_scope_panel_metadata(qtbot) -> None:
    panel = ScopePanel()
    qtbot.addWidget(panel)
    assert panel.panel_id == "scope"
    assert panel.objectName() == "panel__scope"


def test_scope_panel_renders_frame(qtbot) -> None:
    panel = ScopePanel()
    qtbot.addWidget(panel)
    assert panel.has_frame is False
    panel.update_frame(SyntheticFrameSource(64, 48).read())
    assert panel.has_frame is True


def test_scope_panel_ignores_none(qtbot) -> None:
    panel = ScopePanel()
    qtbot.addWidget(panel)
    panel.update_frame(None)
    assert panel.has_frame is False


def test_bgr_to_qimage_takes_a_non_contiguous_frame() -> None:
    wide = np.zeros((4, 8, 3), dtype=np.uint8)
    wide[:, ::2, 2] = 200  # red in every other column
    image = bgr_to_qimage(wide[:, ::2])  # a strided view, as a crop can be
    assert image.width() == 4
    assert image.pixelColor(3, 3).red() == 200


def test_bgr_to_qimage_outlives_its_frame() -> None:
    frame = np.full((2, 2, 3), 9, dtype=np.uint8)
    image = bgr_to_qimage(frame)
    frame[:] = 0
    assert image.pixelColor(0, 0).blue() == 9


# --- the fitted path the views draw through (#347) ----------------------------

#: BGR values, each with a different number in every channel.
_BLUE, _GREEN, _RED, _MIXED = (255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 120, 230)


def _quadrants(width: int = 640, height: int = 480) -> np.ndarray:
    """A frame of four flat colours: blue, green / red, mixed."""
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[: height // 2, : width // 2] = _BLUE
    frame[: height // 2, width // 2 :] = _GREEN
    frame[height // 2 :, : width // 2] = _RED
    frame[height // 2 :, width // 2 :] = _MIXED
    return frame


def _assert_quadrant_colours(image: QImage) -> None:
    """The middle of each quarter, read as RGB, is the frame's colour there."""
    width, height = image.width(), image.height()
    centres = {
        (width // 4, height // 4): _BLUE,
        (3 * width // 4, height // 4): _GREEN,
        (width // 4, 3 * height // 4): _RED,
        (3 * width // 4, 3 * height // 4): _MIXED,
    }
    for (x, y), (blue, green, red) in centres.items():
        colour = image.pixelColor(x, y)
        assert (colour.red(), colour.green(), colour.blue()) == (red, green, blue)


@pytest.mark.parametrize("target", [QSize(160, 120), QSize(640, 480), QSize(1280, 960), QSize()])
def test_fitted_pixmap_keeps_colours_at_any_size(qtbot, target: QSize) -> None:
    """Shrunk, same size, enlarged, or no view size yet: the colours are the frame's."""
    pixmap = bgr_to_fitted_pixmap(_quadrants(), target)
    expected = (640, 480) if target.isEmpty() else (target.width(), target.height())
    assert (pixmap.width(), pixmap.height()) == expected
    _assert_quadrant_colours(pixmap.toImage())


def test_fitted_pixmap_matches_the_copying_path(qtbot) -> None:
    """Same pixels as the QImage the views used to build, when nothing is resized."""
    frame = np.random.default_rng(347).integers(0, 256, (48, 64, 3), dtype=np.uint8)
    fitted = bgr_to_fitted_pixmap(frame, QSize()).toImage()
    reference = bgr_to_qimage(frame).convertToFormat(fitted.format())
    assert fitted == reference


def test_fitted_pixmap_keeps_the_aspect_ratio(qtbot) -> None:
    pixmap = bgr_to_fitted_pixmap(np.zeros((720, 1280, 3), dtype=np.uint8), QSize(640, 480))
    assert (pixmap.width(), pixmap.height()) == (640, 360)
    assert fitted_size((1280, 720), QSize(640, 480)) == (640, 360)


def test_fitted_pixmap_outlives_its_frame(qtbot) -> None:
    """The pixmap owns its pixels: reusing the frame's memory can't change it."""
    frame = np.full((4, 4, 3), 9, dtype=np.uint8)
    pixmap = bgr_to_fitted_pixmap(frame, QSize())
    frame[:] = 0
    del frame
    assert pixmap.toImage().pixelColor(0, 0).blue() == 9


def test_fitted_pixmap_rejects_bad_shape(qtbot) -> None:
    with pytest.raises(ValueError, match="BGR frame"):
        bgr_to_fitted_pixmap(np.zeros((10, 10), dtype=np.uint8), QSize(4, 4))


def test_scope_panel_shows_the_frames_colours(qtbot) -> None:
    panel = ScopePanel()
    qtbot.addWidget(panel)
    panel.resize(320, 240)
    panel.show()
    qtbot.waitExposed(panel)
    panel.update_frame(_quadrants())
    _assert_quadrant_colours(panel._view.pixmap().toImage())


def test_composite_view_shows_the_frames_colours(qtbot) -> None:
    view = CompositeView()
    qtbot.addWidget(view)
    view.resize(320, 240)
    view.show()
    qtbot.waitExposed(view)
    view.show_frame(_quadrants())
    _assert_quadrant_colours(view._label.pixmap().toImage())


def test_a_hidden_scope_panel_draws_nothing_until_shown(qtbot) -> None:
    """A closed or tabbed-away dock costs no drawing, and catches up when shown."""
    panel = ScopePanel()
    qtbot.addWidget(panel)
    panel.resize(320, 240)
    panel.update_frame(_quadrants())
    assert panel.has_frame is True  # it has the frame (capture-to-job still works)
    assert panel._view.pixmap().isNull()  # but drew nothing
    panel.show()
    qtbot.waitExposed(panel)
    _assert_quadrant_colours(panel._view.pixmap().toImage())


def test_a_hidden_composite_view_draws_nothing_until_shown(qtbot) -> None:
    view = CompositeView()
    qtbot.addWidget(view)
    view.resize(320, 240)
    view.show_frame(_quadrants())
    assert view.has_frame is True
    assert view._label.pixmap().isNull()
    view.show()
    qtbot.waitExposed(view)
    _assert_quadrant_colours(view._label.pixmap().toImage())


# --- the screen's own pixels (#558) ------------------------------------------


def test_a_scaled_screen_gets_a_pixmap_at_its_own_pixels() -> None:
    """At 1.25 a logical-size pixmap was smooth-scaled again on every paint (#558)."""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    pixmap = bgr_to_fitted_pixmap(frame, QSize(400, 300), dpr=1.25)

    # 400x300 is 500x375 on screen; 16:9 in that is 500x281, trimmed to 500x280
    # so it's a whole 400x224 logical.
    assert (pixmap.width(), pixmap.height()) == (500, 280)
    assert pixmap.devicePixelRatio() == 1.25
    shown = pixmap.deviceIndependentSize()
    assert (shown.width(), shown.height()) == (400, 224)


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 1.75, 2.0, 0.75])
@pytest.mark.parametrize("target", [(1063, 599), (323, 431), (401, 226), (17, 9)])
def test_a_fitted_pixmap_is_a_whole_number_of_logical_pixels(dpr, target) -> None:
    """QLabel smooth-scales one that isn't on every paint (#558)."""
    frame = np.zeros((540, 960, 3), dtype=np.uint8)

    pixmap = bgr_to_fitted_pixmap(frame, QSize(*target), dpr=dpr)

    shown = pixmap.deviceIndependentSize()
    assert shown.width() == pytest.approx(round(shown.width()), abs=1e-6)
    assert shown.height() == pytest.approx(round(shown.height()), abs=1e-6)
    assert shown.width() <= target[0] and shown.height() <= target[1]
    assert shown.width() / shown.height() == pytest.approx(
        16 / 9, rel=0.5 if target == (17, 9) else 0.03
    )


def test_a_view_not_laid_out_yet_gets_the_frame_as_it_is() -> None:
    pixmap = bgr_to_fitted_pixmap(np.zeros((48, 64, 3), dtype=np.uint8), QSize(), dpr=2.0)

    assert (pixmap.width(), pixmap.height()) == (64, 48)
    assert pixmap.devicePixelRatio() == 1.0


def test_the_views_fit_frames_at_their_own_ratio(qtbot, monkeypatch) -> None:
    """Each view hands its own device pixel ratio to the fit (#558)."""
    from benchhud.shell import composite_view
    from benchhud.shell.panels import scope as scope_module
    from benchhud.shell.panels import thermal as thermal_module
    from benchhud.shell.panels.thermal import ThermalPanel

    asked: list[float] = []

    def spy(frame, target, dpr=1.0):
        asked.append(dpr)
        return bgr_to_fitted_pixmap(frame, target, dpr)

    for module in (scope_module, thermal_module, composite_view):
        monkeypatch.setattr(module, "bgr_to_fitted_pixmap", spy)
    scope, thermal, view = ScopePanel(), ThermalPanel(), CompositeView()
    for widget, label in ((scope, scope._view), (thermal, thermal._view), (view, view._label)):
        qtbot.addWidget(widget)
        widget.resize(320, 240)
        widget.show()
        label.devicePixelRatioF = lambda: 2.0  # what Qt says on a 2x screen

    scope.update_frame(np.zeros((480, 640, 3), dtype=np.uint8))
    thermal.update_temps(np.full((192, 256), 30.0, dtype=np.float32))
    view.show_frame(np.zeros((480, 640, 3), dtype=np.uint8))

    assert asked[-3:] == [2.0, 2.0, 2.0]


_CLICK_ON_A_2X_SCREEN = """
import numpy as np
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication
app = QApplication([])
from benchhud.shell.composite_view import CompositeView
view = CompositeView()
view.resize(400, 300)
view.show()
app.processEvents()
view.show_frame(np.zeros((360, 640, 3), dtype=np.uint8))
label = view._label
pixmap = label.pixmap()
shown = pixmap.deviceIndependentSize()
left = (label.width() - shown.width()) / 2
top = (label.height() - shown.height()) / 2
x, y = view.frame_point(QPointF(left + shown.width() / 2, top + shown.height() / 4))
print(label.devicePixelRatioF(), pixmap.width(), pixmap.devicePixelRatio(), x, y)
"""


def test_a_click_maps_to_the_frame_on_a_2x_screen() -> None:
    """Calibration clicks still land right when the pixmap is in the screen's pixels.

    A real 2x screen needs the scale set before Qt starts, so this runs apart.
    """
    import os
    import subprocess
    import sys

    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": "2"}
    out = subprocess.run(
        [sys.executable, "-c", _CLICK_ON_A_2X_SCREEN],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    ratio, width, pixmap_ratio, x, y = (float(v) for v in out.stdout.split()[-5:])

    assert ratio == 2.0 and pixmap_ratio == 2.0
    assert width == 800  # 400 logical pixels wide, drawn at the screen's 800
    assert x == pytest.approx(320, abs=3) and y == pytest.approx(90, abs=3)


def test_a_paused_thermal_frame_shows_dimmed(qtbot) -> None:
    from benchhud.shell.panels.thermal import PAUSED_BRIGHTNESS, ThermalPanel

    panel = ThermalPanel()
    qtbot.addWidget(panel)
    panel.resize(256, 230)
    panel.show()
    panel.set_style(auto_range=False, tmin=0.0, tmax=100.0, colormap=0)
    panel.update_temps(np.full((192, 256), 100.0, dtype=np.float32))  # the top of the map
    lit = panel._view.pixmap().toImage().pixelColor(5, 5).lightness()

    panel.set_paused(True)
    dim = panel._view.pixmap().toImage().pixelColor(5, 5).lightness()

    assert dim == pytest.approx(lit * PAUSED_BRIGHTNESS, abs=3)


# --- the scope panel on the GPU (#593) --------------------------------------------


@pytest.fixture
def gpu_scope(qtbot):
    panel = ScopePanel(gpu=True)
    qtbot.addWidget(panel)
    panel.resize(340, 300)
    panel.show()
    qtbot.waitExposed(panel)
    return panel


def test_the_gpu_scope_picture_is_fitted_and_centred_in_the_view(gpu_scope):
    gpu_scope.update_frame(np.zeros((540, 960, 3), dtype=np.uint8))

    assert gpu_scope.draws_on_gpu
    view = gpu_scope._view
    rect = gpu_scope._gpu.rect
    assert rect.width() == view.width()  # 16:9 in a taller dock: full width
    assert rect.height() == pytest.approx(view.width() * 9 / 16, abs=1)
    assert rect.y() == pytest.approx((view.height() - rect.height()) / 2, abs=1)
    assert view.text() == ""  # "No signal" went with the first frame
    assert view.pixmap().isNull()  # and nothing is drawn the old way


def test_a_hidden_gpu_scope_draws_nothing(qtbot):
    panel = ScopePanel(gpu=True)
    qtbot.addWidget(panel)
    panel.update_frame(np.zeros((540, 960, 3), dtype=np.uint8))

    assert not panel.draws_on_gpu  # nothing made until it's shown (#347)
    assert panel.has_frame


def test_the_scope_panel_keeps_the_qlabel_without_opengl(qtbot):
    panel = ScopePanel()  # offscreen: no OpenGL
    qtbot.addWidget(panel)
    panel.resize(340, 300)
    panel.show()
    panel.update_frame(np.zeros((540, 960, 3), dtype=np.uint8))

    assert not panel.draws_on_gpu
    assert not panel._view.pixmap().isNull()
