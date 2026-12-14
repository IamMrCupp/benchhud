"""The central composite view — the HUD's main image.

Shows the scope frame with the thermal overlay applied (via
:func:`benchhud.overlay.composite.compose`), which is also what gets pushed to
the virtual camera. Degrades gracefully: scope-only or thermal-only when just
one feed is live, and a hint when neither is.
"""

from __future__ import annotations

import logging
import os

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QImage, QMouseEvent, QPainter, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from benchhud.shell.qt_image import bgr_to_fitted_pixmap, fitted_size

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


_PLACEHOLDER = (
    "benchhud — composite / preview area\n\n"
    "Start a camera (or View → Demo mode) to see the scope + thermal composite."
)


class CompositeView(QWidget):
    """Displays the composited BGR frame, scaled to fit.

    With OpenGL (#590) the frame goes to a GPU-drawn child sized to the fitted
    picture and centred, so the bars around it are this widget's own themed
    background. Without, it's scaled in OpenCV and shown in a QLabel.
    """

    #: A click on the picture, in the frame's own pixels (thermal calibration, #243).
    clicked = Signal(float, float)

    def __init__(self, parent: QWidget | None = None, *, gpu: bool | None = None) -> None:
        super().__init__(parent)
        self._frame: np.ndarray | None = None
        self._gpu_wanted = gpu
        self._gpu: QWidget | None = None

        self._label = QLabel(_PLACEHOLDER)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        self._label.setMinimumWidth(1)  # never force a wide window

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._label)

    @property
    def has_frame(self) -> bool:
        return self._frame is not None

    @property
    def draws_on_gpu(self) -> bool:
        """Whether frames are drawn by the OpenGL child (#590)."""
        return self._gpu is not None

    def show_frame(self, frame: np.ndarray | None) -> None:
        """Display a BGR frame. ``None`` keeps whatever is already shown."""
        if frame is None:
            return
        self._frame = frame  # kept, not copied: redrawn from on resize and show
        self._render()

    def _use_gpu(self) -> bool:
        if self._gpu is not None:
            return True
        wanted = self._gpu_wanted if self._gpu_wanted is not None else gpu_available()
        if not wanted:
            return False
        self._gpu = _gpu_frame_widget(self)
        self._label.clear()  # the placeholder goes; the bars are this widget's background
        self._gpu.show()
        return True

    def _frame_rect(self) -> QRect:
        """Where the picture sits, in this widget's pixels: fitted and centred."""
        assert self._frame is not None
        height, width = self._frame.shape[:2]
        dpr = self.devicePixelRatioF()
        # Whole device pixels both ways, so the GPU maps texel rows to screen rows.
        device = fitted_size((width, height), self.size() * dpr)
        w, h = max(1, round(device[0] / dpr)), max(1, round(device[1] / dpr))
        return QRect((self.width() - w) // 2, (self.height() - h) // 2, w, h)

    def _render(self) -> None:
        # Nothing is drawn while the view is hidden; showEvent catches it up (#347).
        if self._frame is None or not self.isVisible():
            return
        if self._use_gpu():
            rect = self._frame_rect()
            if self._gpu.geometry() != rect:
                self._gpu.setGeometry(rect)
            dpr = self.devicePixelRatioF()
            device = (max(1, round(rect.width() * dpr)), max(1, round(rect.height() * dpr)))
            self._gpu.set_frame(_shrunk_for(self._frame, device))
            return
        label = self._label
        label.setPixmap(bgr_to_fitted_pixmap(self._frame, label.size(), label.devicePixelRatioF()))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._render()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._render()

    def frame_point(self, pos: QPointF) -> tuple[float, float] | None:
        """Where a point in this widget falls on the frame, or None if off it."""
        if self._frame is None:
            return None
        if self._gpu is not None:
            shown = self._gpu.geometry()
            left, top = float(shown.x()), float(shown.y())
            shown_w, shown_h = float(shown.width()), float(shown.height())
            x, y = pos.x() - left, pos.y() - top
        else:
            pixmap = self._label.pixmap()
            if pixmap is None or pixmap.isNull():
                return None
            local = self._label.mapFrom(self, pos.toPoint())
            # In the label's (logical) pixels: the pixmap may be in the screen's.
            shown_size = pixmap.deviceIndependentSize()
            shown_w, shown_h = shown_size.width(), shown_size.height()
            x = local.x() - (self._label.width() - shown_w) / 2.0
            y = local.y() - (self._label.height() - shown_h) / 2.0
        if not (0 <= x < shown_w and 0 <= y < shown_h):
            return None
        height, width = self._frame.shape[:2]
        return x * width / shown_w, y * height / shown_h

    def set_picking(self, picking: bool) -> None:
        """A crosshair while a click is wanted."""
        cursor = Qt.CursorShape.CrossCursor if picking else Qt.CursorShape.ArrowCursor
        self.setCursor(cursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        point = self.frame_point(event.position())
        if point is not None and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(*point)
        super().mousePressEvent(event)
