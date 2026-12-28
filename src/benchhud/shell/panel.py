"""Base class for HUD panels.

A panel is just a ``QWidget`` with two bits of metadata: a stable ``panel_id``
(used for the dock's ``objectName``, which is what makes Qt's layout
save/restore work) and a human ``panel_title`` shown in the dock title bar.
Concrete panels — scope, thermal, telemetry, tools — subclass this in later
phases.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QWidget

#: Margins inside a dock panel. macOS's default of 20 px a side spent 40 px of
#: a narrow dock on nothing (#230).
PANEL_MARGINS = (8, 8, 8, 8)


def on_screen(widget: QWidget) -> bool:
    """Whether ``widget`` is shown inside its window, where drawing it shows.

    ``isVisible()`` isn't enough: Qt keeps a dock whose tab is behind another
    "visible" and parks it outside the window, at about (-500, -500). Drawing a
    parked panel is work nobody sees. Worse, an ``update()`` on a GPU child
    there makes Qt repaint every other parked dock with it, every frame (#593).
    """
    if not widget.isVisible():
        return False
    window = widget.window()
    if window is widget:
        return True
    return QRect(widget.mapTo(window, QPoint(0, 0)), widget.size()).intersects(window.rect())


class Panel(QWidget):
    """A dockable HUD panel.

    Subclasses must set a non-empty, stable :attr:`panel_id`.
    """

    panel_id: str = ""
    panel_title: str = "Panel"

    #: Whether this panel's content is sensitive — must never reach a stream
    #: surface. The compositor and the browser-source whitelist exclude a
    #: sensitive panel (see :mod:`benchhud.output.onair`). It defaults safe for
    #: the bench panels; recon panels override it to ``True``, so a surface is
    #: off air unless someone has decided it is safe to show.
    sensitive: bool = False

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if not self.panel_id:
            raise ValueError(f"{type(self).__name__} must set a non-empty panel_id")
        self.setObjectName(f"panel__{self.panel_id}")

    def dock_visibility_changed(self, shown: bool) -> None:
        if shown:
            self.dock_shown()

    def dock_shown(self) -> None:
        """The panel's dock came to the front: its tab was picked, or it opened.

        A panel that skips drawing while it's off screen (:func:`on_screen`)
        catches up here. A tab change sends no ``showEvent``: the dock was never
        hidden, only parked.
        """
