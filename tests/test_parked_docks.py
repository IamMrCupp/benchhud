"""Panels whose dock tab is behind another draw nothing (#593).

Qt keeps a tabbed-away dock "visible" and parks it outside the window. A GPU
child updated there made Qt repaint every other parked dock, every frame, so a
parked panel must skip drawing and catch up when its tab comes back.
"""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtWidgets import QLabel, QMainWindow

from benchhud.shell.gpu_frame import GpuPicture
from benchhud.shell.panel import on_screen
from benchhud.shell.panel_manager import PanelManager
from benchhud.shell.panels.scope import ScopePanel
from benchhud.shell.panels.thermal import ThermalPanel

FRAME = np.zeros((540, 960, 3), dtype=np.uint8)
TEMPS = np.linspace(20.0, 80.0, 256 * 192, dtype=np.float32).reshape(256, 192)


@pytest.fixture
def feeds(qtbot):
    """A window with Scope and Thermal tabbed in one dock area, as the HUD's Feeds."""

    def make(*, gpu: bool = False):
        window = QMainWindow()
        qtbot.addWidget(window)
        window.setCentralWidget(QLabel("composite"))
        manager = PanelManager(window)
        scope = ScopePanel(gpu=gpu)
        thermal = ThermalPanel()
        scope_dock = manager.add_panel(scope)
        thermal_dock = manager.add_panel(thermal)
        window.tabifyDockWidget(scope_dock, thermal_dock)
        window.resize(1000, 700)
        window.show()
        qtbot.waitExposed(window)
        return manager, scope, thermal

    return make


def _front(qtbot, manager: PanelManager, panel_id: str) -> None:
    manager.dock(panel_id).raise_()
    qtbot.waitUntil(lambda: on_screen(manager.panel(panel_id)))


def test_a_tabbed_away_panel_is_visible_to_qt_but_not_on_screen(qtbot, feeds):
    manager, scope, thermal = feeds()
    _front(qtbot, manager, "thermal")

    assert scope.isVisible()  # what the old check went by
    assert not on_screen(scope)
    assert on_screen(thermal)


def test_a_parked_scope_panel_draws_nothing_until_its_tab_comes_back(qtbot, feeds):
    manager, scope, _thermal = feeds()
    _front(qtbot, manager, "scope")  # sized for real first, so no resize redraws it later
    _front(qtbot, manager, "thermal")

    scope.update_frame(FRAME)
    assert scope.has_frame
    assert scope._view.pixmap().isNull()

    _front(qtbot, manager, "scope")  # no new frame: dock_shown catches it up
    assert not scope._view.pixmap().isNull()


def test_a_parked_thermal_panel_draws_nothing_until_its_tab_comes_back(qtbot, feeds):
    manager, _scope, thermal = feeds()
    _front(qtbot, manager, "scope")

    thermal.update_temps(TEMPS)
    assert thermal._view.pixmap().isNull()

    _front(qtbot, manager, "thermal")
    assert not thermal._view.pixmap().isNull()


def test_a_parked_gpu_scope_stops_updating_its_gpu_child(qtbot, feeds, monkeypatch):
    shown: list[int] = []
    real_show = GpuPicture.show
    monkeypatch.setattr(GpuPicture, "show", lambda self, f: (shown.append(1), real_show(self, f)))
    manager, scope, _thermal = feeds(gpu=True)

    _front(qtbot, manager, "scope")
    scope.update_frame(FRAME)
    assert scope.draws_on_gpu
    drawn = len(shown)
    assert drawn >= 1

    _front(qtbot, manager, "thermal")
    for _ in range(5):
        scope.update_frame(FRAME)
    assert len(shown) == drawn  # nothing reaches the parked GL child

    _front(qtbot, manager, "scope")
    assert len(shown) == drawn + 1  # caught up once on the way back
