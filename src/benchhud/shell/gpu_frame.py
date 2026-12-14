"""A frame drawn on the GPU, fitted and centred in a host widget (#590, #593).

Shared by the composite view and the scope and thermal panels. The frame is
uploaded as it comes and the GPU scales it (bilinear), instead of a cv2 resize,
a pixmap conversion and a raster paint every frame: on the bench that was the
bulk of the GUI thread's paint cost. The picture is a child sized to the fitted
rect, so whatever is around it is still the host's own themed background.
"""

from __future__ import annotations

import logging
import os

import cv2
import numpy as np
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from benchhud.shell.qt_image import fitted_size

log = logging.getLogger(__name__)

#: Set to 0 to draw the view the old way, through a QLabel, even with OpenGL.
GPU_ENV = "BENCHHUD_GPU_VIEW"

_gpu_ok: bool | None = None


def gpu_available() -> bool:
    """Whether the composite view can draw through OpenGL here (checked once).

    No on Qt's offscreen and minimal platforms (tests, CI), when the
    environment says ``BENCHHUD_GPU_VIEW=0``, or when no OpenGL context can be
    made; the view then draws through a QLabel, as it always did.
    """
    global _gpu_ok
    if _gpu_ok is None:
        _gpu_ok = _probe_gpu()
        log.info("composite view draws %s", "on the GPU" if _gpu_ok else "through a QLabel")
    return _gpu_ok


def _probe_gpu() -> bool:
    if os.environ.get(GPU_ENV, "").strip() == "0":
        return False
    if QApplication.platformName() in ("offscreen", "minimal", ""):
        return False
    try:
        from PySide6.QtGui import QOffscreenSurface, QOpenGLContext

        context = QOpenGLContext()
        if not context.create():
            return False
        surface = QOffscreenSurface()
        surface.setFormat(context.format())
        surface.create()
        ok = context.makeCurrent(surface)
        context.doneCurrent()
        return bool(ok)
    except Exception:
        log.exception("OpenGL check failed")
        return False


def _gpu_frame_widget(parent: QWidget) -> QWidget:
    """A QOpenGLWidget that draws one BGR frame, GPU-scaled to fill itself (#590)."""
    from PySide6.QtOpenGLWidgets import QOpenGLWidget

    class GpuFrame(QOpenGLWidget):
        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self._image: QImage | None = None
            self._pixels: np.ndarray | None = None  # what _image points into
            # Clicks belong to the view around it (frame_point, calibration).
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        def set_frame(self, frame: np.ndarray) -> None:
            pixels = np.ascontiguousarray(frame, dtype=np.uint8)
            height, width = pixels.shape[:2]
            self._image = QImage(pixels.data, width, height, 3 * width, QImage.Format.Format_BGR888)
            self._pixels = pixels
            self.update()

        def paintGL(self) -> None:
            if self._image is None:
                return
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)  # bilinear
            painter.drawImage(QRectF(self.rect()), self._image)
            painter.end()

    return GpuFrame(parent)


def _shrunk_for(frame: np.ndarray, device: tuple[int, int]) -> np.ndarray:
    """Halve ``frame`` in OpenCV while it's at least twice ``device``.

    The GPU's bilinear filter skips pixels on a shrink past 2x; a 2x bilinear
    step is an exact 2x2 average, as in :func:`benchhud.shell.qt_image._resized`.
    """
    height, width = frame.shape[:2]
    while width >= 2 * device[0] and height >= 2 * device[1] and width > 1 and height > 1:
        width, height = width // 2, height // 2
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
    return frame


class GpuPicture:
    """A GPU-drawn frame inside ``host``, fitted to it and centred.

    The host keeps its own look (background, placeholder text); this only adds
    a mouse-transparent child over the fitted part of it.
    """

    def __init__(self, host: QWidget) -> None:
        self._host = host
        self._widget = _gpu_frame_widget(host)
        self._shape: tuple[int, int] | None = None

    @property
    def rect(self) -> QRect:
        """Where the picture is, in the host's pixels."""
        return self._widget.geometry()

    @property
    def visible(self) -> bool:
        return not self._widget.isHidden()

    def fitted_rect(self, frame_size: tuple[int, int]) -> QRect:
        """Where a ``(width, height)`` frame sits in the host: fitted, centred."""
        host = self._host
        dpr = host.devicePixelRatioF()
        device = fitted_size(frame_size, host.size() * dpr)
        w, h = max(1, round(device[0] / dpr)), max(1, round(device[1] / dpr))
        return QRect((host.width() - w) // 2, (host.height() - h) // 2, w, h)

    def show(self, frame: np.ndarray) -> None:
        """Draw ``frame`` (BGR) fitted to the host."""
        height, width = frame.shape[:2]
        rect = self.fitted_rect((width, height))
        if self._widget.geometry() != rect:
            self._widget.setGeometry(rect)
        dpr = self._host.devicePixelRatioF()
        device = (max(1, round(rect.width() * dpr)), max(1, round(rect.height() * dpr)))
        self._widget.set_frame(_shrunk_for(frame, device))
        if self._widget.isHidden():
            self._widget.show()
            self._widget.raise_()

    def hide(self) -> None:
        self._widget.hide()
