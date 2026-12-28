"""The central composite view — the HUD's main image.

Shows the scope frame with the thermal overlay applied (via
:func:`benchhud.overlay.composite.compose`), which is also what gets pushed to
the virtual camera. Degrades gracefully: scope-only or thermal-only when just
one feed is live, and a hint when neither is.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from benchhud.shell.gpu_frame import GPU_ENV, GpuPicture, gpu_available
from benchhud.shell.qt_image import bgr_to_fitted_pixmap

__all__ = ["GPU_ENV", "CompositeView", "gpu_available"]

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
        self._gpu: GpuPicture | None = None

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
        self._gpu = GpuPicture(self)
        self._label.clear()  # the placeholder goes; the bars are this widget's background
        return True

    def _render(self) -> None:
        # Nothing is drawn while the view is hidden; showEvent catches it up (#347).
        if self._frame is None or not self.isVisible():
            return
        if self._use_gpu():
            self._gpu.show(self._frame)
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
            shown = self._gpu.rect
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
