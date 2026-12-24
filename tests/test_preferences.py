"""Tests for the preferences dialog + menu wiring (hardware-free)."""

from __future__ import annotations

from benchhud.config import Config, ToolConfig
from benchhud.devices.discovery import CameraDevice, SerialDevice
from benchhud.shell.main_window import MainWindow
from benchhud.shell.preferences import PreferencesDialog


class _FakeScanner:
    def __init__(self, cameras, ports) -> None:
        self._cameras = cameras
        self._ports = ports

    def cameras(self):
        return list(self._cameras)

    def serial_ports(self):
        return list(self._ports)


def _scanner() -> _FakeScanner:
    return _FakeScanner(
        cameras=[
            CameraDevice("/dev/video4", "YW3609A", 1),
            CameraDevice("/dev/video6", "Thermal Camera (UVC)", 2),
        ],
        ports=[SerialDevice("/dev/ttyUSB0", "CH340 serial")],
    )


def test_populates_device_dropdowns(qtbot) -> None:
    dialog = PreferencesDialog(Config(), _scanner())
    qtbot.addWidget(dialog)
    assert dialog.scope_combo.count() == 3  # "(none)" + two cameras
    assert dialog.serial_combo.count() == 1
    # userData carries the identifier the capture layer opens; "(none)" is empty.
    assert dialog.scope_combo.itemData(0) == ""
    assert dialog.scope_combo.itemData(1) == "/dev/video4"


def test_preselects_configured_device(qtbot) -> None:
    config = Config()
    config.panels.scope.device = "/dev/video4"
    config.panels.thermal.device = "/dev/video6"
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.scope_combo.currentData() == "/dev/video4"
    assert dialog.thermal_combo.currentData() == "/dev/video6"


def test_configured_but_undetected_device_preserved(qtbot) -> None:
    config = Config()
    config.panels.scope.device = "/dev/video99"  # not in the scan
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.scope_combo.currentData() == "/dev/video99"
    assert "not connected right now" in dialog.scope_combo.currentText()


def test_rescan_repopulates(qtbot) -> None:
    # Empty device fields so there's no "configured but not connected right now" fallback entry.
    config = Config()
    config.panels.scope.device = ""
    config.panels.thermal.device = ""
    config.panels.telemetry.port = ""
    scanner = _FakeScanner(cameras=[], ports=[])
    dialog = PreferencesDialog(config, scanner)
    qtbot.addWidget(dialog)
    assert dialog.scope_combo.count() == 1  # just "(none)"
    scanner._cameras = [CameraDevice("/dev/video0", "cam", 0)]
    dialog.rescan_devices()
    assert dialog.scope_combo.count() == 2


def test_tools_table_reflects_config(qtbot) -> None:
    config = Config()
    config.tools = [ToolConfig("OpenBoardView", "openboardview")]
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.tools_table.rowCount() == 1
    assert dialog.tools_table.item(0, 0).text() == "OpenBoardView"


def test_apply_writes_selections_to_config(qtbot) -> None:
    config = Config()
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    dialog.scope_combo.setCurrentIndex(1)  # /dev/video4
    dialog.thermal_combo.setCurrentIndex(2)  # /dev/video6
    dialog.serial_combo.setCurrentIndex(0)  # /dev/ttyUSB0
    dialog.output_fps.setValue(24)
    dialog.logging_combo.setCurrentText("DEBUG")
    dialog._append_tool_row("minipro-gui", "minipro-gui")

    dialog.apply_to_config()

    assert config.panels.scope.device == "/dev/video4"
    assert config.panels.thermal.device == "/dev/video6"
    assert config.panels.thermal.enabled  # picking a thermal camera turns it on
    assert config.panels.telemetry.port == "/dev/ttyUSB0"
    assert config.output.fps == 24
    assert config.shell.logging.level == "DEBUG"
    assert config.tools == [ToolConfig("minipro-gui", "minipro-gui")]


def test_faults_tab_populates_and_applies(qtbot) -> None:
    config = Config()
    config.faults.auto_log = True
    config.faults.current_threshold_a = 2.0
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    # populated from config
    assert dialog.fault_auto_log.isChecked() is True
    assert dialog.fault_threshold.value() == 2.0

    dialog.fault_auto_log.setChecked(False)
    dialog.fault_threshold.setValue(3.5)
    dialog.apply_to_config()

    assert config.faults.auto_log is False
    assert config.faults.current_threshold_a == 3.5


def test_accept_calls_on_save(qtbot) -> None:
    saved: list[Config] = []
    config = Config()
    dialog = PreferencesDialog(config, _scanner(), on_save=saved.append)
    qtbot.addWidget(dialog)
    dialog.accept()
    assert saved == [config]


def test_remove_tool_row(qtbot) -> None:
    config = Config()
    config.tools = [ToolConfig("a", "a"), ToolConfig("b", "b")]
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    dialog.tools_table.setCurrentCell(0, 0)
    dialog._remove_selected_tool()
    dialog.apply_to_config()
    assert [t.name for t in config.tools] == ["b"]


def test_main_window_has_preferences_action(qtbot) -> None:
    window = MainWindow(scanner=_scanner())
    qtbot.addWidget(window)
    assert window.preferences_action.text() == "Preferences…"


def test_open_preferences_returns_dialog(qtbot) -> None:
    window = MainWindow(scanner=_scanner())
    qtbot.addWidget(window)
    dialog = window.open_preferences()
    assert isinstance(dialog, PreferencesDialog)
    assert dialog.scope_combo.count() == 3
    dialog.close()


def test_inventory_tab_round_trips_to_config(qtbot) -> None:
    config = Config()
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    dialog.inventory_base_url.setText("  http://parts:8000  ")
    dialog.inventory_token.setText("tok")

    dialog.apply_to_config()

    assert config.inventory.base_url == "http://parts:8000"
    assert config.inventory.token == "tok"


def test_inventory_token_field_is_masked(qtbot) -> None:
    dialog = PreferencesDialog(Config(), _scanner())
    qtbot.addWidget(dialog)
    from PySide6.QtWidgets import QLineEdit

    assert dialog.inventory_token.echoMode() == QLineEdit.EchoMode.Password


def test_none_deselects_a_camera_and_turns_thermal_off(qtbot) -> None:
    config = Config()
    config.panels.thermal.enabled = True
    config.panels.thermal.device = "/dev/video6"
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    dialog.thermal_combo.setCurrentIndex(0)  # "(none)"
    dialog.apply_to_config()
    assert config.panels.thermal.device == ""
    assert not config.panels.thermal.enabled


def test_empty_config_preselects_none(qtbot) -> None:
    config = Config()
    config.panels.thermal.device = ""
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.thermal_combo.currentText() == "(none)"


def test_graph_overlay_settings_round_trip(qtbot) -> None:
    config = Config()
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    dialog.graph_enabled.setChecked(True)
    dialog.graph_corner.setCurrentIndex(dialog.graph_corner.findData("top-left"))
    dialog.graph_window.setValue(90)
    dialog.graph_opacity.setValue(0.7)
    dialog.apply_to_config()
    assert config.graph_overlay.enabled
    assert config.graph_overlay.corner == "top-left"
    assert config.graph_overlay.window_seconds == 90.0
    assert config.graph_overlay.opacity == 0.7


def test_overlay_theme_and_layout_round_trip(qtbot) -> None:
    config = Config()
    config.telemetry_overlay.theme = "phosphor"
    config.telemetry_overlay.layout = "compact"
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.overlay_theme.currentData() == "phosphor"
    assert dialog.overlay_layout.currentData() == "compact"
    assert dialog.overlay_theme.count() == 8
    dialog.overlay_theme.setCurrentIndex(dialog.overlay_theme.findData("burnwright"))
    dialog.overlay_layout.setCurrentIndex(dialog.overlay_layout.findData("strip"))
    dialog.apply_to_config()
    assert config.telemetry_overlay.theme == "burnwright"
    assert config.telemetry_overlay.layout == "strip"


def test_an_unknown_overlay_theme_shows_and_saves_the_default(qtbot) -> None:
    config = Config()
    config.telemetry_overlay.theme = "gone-in-a-later-release"
    config.telemetry_overlay.layout = "sideways"
    dialog = PreferencesDialog(config, _scanner())
    qtbot.addWidget(dialog)
    assert dialog.overlay_theme.currentData() == "graphite"
    assert dialog.overlay_layout.currentData() == "strip"
    dialog.apply_to_config()
    assert config.telemetry_overlay.theme == "graphite"
    assert config.telemetry_overlay.layout == "strip"


def test_find_fills_in_the_address_and_asks_for_the_token(qtbot) -> None:
    from benchhud.local_services import INTAKE, PARTS, LocalService

    asked: list[str] = []

    def find(app: str):
        asked.append(app)
        if app == INTAKE:
            return LocalService(INTAKE, "0.4.1", "http://127.0.0.1:8401")
        return None

    config = Config()
    dialog = PreferencesDialog(config, _scanner(), find_service=find)
    qtbot.addWidget(dialog)
    assert asked == [], "nothing is probed until the button is pressed"

    dialog.intake_find.click()
    assert dialog.intake_base_url.text() == "http://127.0.0.1:8401"
    assert dialog.intake_token.text() == "", "a token is never invented"
    assert "0.4.1" in dialog.intake_found.text()
    assert "token" in dialog.intake_found.text()

    dialog.inventory_find.click()
    assert dialog.inventory_base_url.text() == ""
    assert "No bench-parts answered" in dialog.inventory_found.text()
    assert asked == [INTAKE, PARTS]

    dialog.apply_to_config()
    assert config.intake.base_url == "http://127.0.0.1:8401"
    assert config.inventory.base_url == ""


def test_find_keeps_a_token_that_is_already_there(qtbot) -> None:
    from benchhud.local_services import PARTS, LocalService

    config = Config()
    config.inventory.base_url = "http://old.example:8000"
    config.inventory.token = "kept"
    dialog = PreferencesDialog(
        config,
        _scanner(),
        find_service=lambda app: LocalService(PARTS, "", "http://127.0.0.1:8402"),
    )
    qtbot.addWidget(dialog)

    dialog.inventory_find.click()
    assert dialog.inventory_base_url.text() == "http://127.0.0.1:8402"
    assert dialog.inventory_token.text() == "kept"
    assert "Paste" not in dialog.inventory_found.text()
