"""Preferences dialog — device selection, tools, output, and logging.

Populates device dropdowns from a :class:`DeviceScanner` (so you pick a scope /
thermal cam and serial port instead of hand-editing paths), edits the launcher
tool list, and adjusts output + logging. OK writes everything back into the
config and calls the save callback. The scanner and save callback are injected,
so the whole dialog is testable offscreen with no hardware.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from benchhud.boards.library import DEFAULT_EXTENSIONS
from benchhud.capture.modes import camera_modes, describe
from benchhud.chips.builder import KIND_DIR, left_out, name_key, probe_folder
from benchhud.chips.dir_source import FROM_FILES, FROM_INDEX, LoadReport
from benchhud.config import CHIP_SOURCE_ON_AIR, ChipSourceConfig, Config, ToolConfig
from benchhud.devices.discovery import (
    BY_ID_DIR,
    CameraDevice,
    DeviceScanner,
    SerialDevice,
    same_device,
)
from benchhud.launcher.catalog import is_command_line
from benchhud.local_services import INTAKE, PARTS, LocalService
from benchhud.local_services import find as find_local_service
from benchhud.output import softcam_register
from benchhud.output.loopback_probe import LoopbackNode, loopback_nodes
from benchhud.overlay.instrument_theme import DEFAULT_LAYOUT, DEFAULT_THEME
from benchhud.overlay.instrument_theme import THEMES as INSTRUMENT_THEMES
from benchhud.shell.qt_util import fit_combo_popup, grow_fields
from benchhud.shell.tool_picker import ToolPickerDialog
from benchhud.terminal import SUPPORTED as TERMINAL_SUPPORTED
from benchhud.terminal import login_shell

SaveCallback = Callable[[Config], None]
#: (folder) -> what reading it as a chip source comes to. Reads the disk.
ChipProbe = Callable[[str], LoadReport]
#: Runs a job off the GUI thread.
Executor = Callable[[Callable[[], None]], None]
# The Chips table's columns.
_CHIP_NAME, _CHIP_FOLDER, _CHIP_ON, _CHIP_ON_AIR, _CHIP_LOADED = range(5)
#: Said under the Chips table when there are sources and none is on air. It's
#: here, on the operator's screen, because the card itself gives no hint.
NO_SOURCE_ON_AIR = (
    "No source is on air, so the Chip panel and the inventory row won't find any chip."
    " Find chip still uses every source."
)


class _ChipRow(NamedTuple):
    """One row of the Chips table."""

    name: str = ""
    folder: str = ""
    on: bool = True
    on_air: bool = CHIP_SOURCE_ON_AIR
    kind: str = KIND_DIR

    def entry(self) -> ChipSourceConfig:
        """The config entry this row is saved as."""
        return ChipSourceConfig(
            name=_chip_source_name(self.name, self.folder),
            kind=self.kind,
            path=self.folder,
            enabled=self.on,
            on_air=self.on_air,
        )


_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_OVERLAY_CORNERS = (
    ("Bottom left", "bottom-left"),
    ("Bottom right", "bottom-right"),
    ("Top left", "top-left"),
    ("Top right", "top-right"),
)
#: The on-stream instrument's layouts (#611), first is the default.
_OVERLAY_LAYOUTS = (
    ("Strip: readouts in one row", "strip"),
    ("Compact: readouts 2 x 2", "compact"),
)
_BOARD_VIEWERS = (
    ("Auto (any installed)", "auto"),
    ("OpenBoardView", "openboardview"),
    ("FlexBV", "flexbv"),
)


def _thread_executor(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="chips-check", daemon=True).start()


class PreferencesDialog(QDialog):
    #: (round, folder, what reading it came to) — sent from the worker that read it.
    _chip_folder_checked = Signal(int, str, object)

    def __init__(
        self,
        config: Config,
        scanner: DeviceScanner,
        *,
        on_save: SaveCallback | None = None,
        loopback_nodes: Callable[[], list[LoopbackNode]] = loopback_nodes,
        camera_modes: Callable[[str], list[tuple[int, int]]] = camera_modes,
        find_service: Callable[[str], LocalService | None] = find_local_service,
        platform: str = sys.platform,
        virtual_camera_status: Callable[
            [], softcam_register.SoftcamStatus
        ] = softcam_register.status,
        virtual_camera_register: Callable[[], Path] = softcam_register.register,
        chip_probe: ChipProbe = probe_folder,
        run_in_background: Executor = _thread_executor,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._scanner = scanner
        self._on_save = on_save
        self._loopback_nodes = loopback_nodes
        self._camera_modes = camera_modes
        self._find_service = find_service
        self._linux = platform.startswith("linux")
        self._windows = platform.startswith("win")
        self._virtual_camera_status = virtual_camera_status
        self._virtual_camera_register = virtual_camera_register
        self._chip_probe = chip_probe
        self._run_in_background = run_in_background
        self.setWindowTitle("benchhud — Preferences")

        tabs = QTabWidget()
        tabs.addTab(self._build_devices_tab(), "Devices")
        tabs.addTab(self._build_output_tab(), "Output")
        tabs.addTab(self._build_tools_tab(), "Tools")
        tabs.addTab(self._build_faults_tab(), "Faults")
        tabs.addTab(self._build_terminal_tab(), "Terminal")
        tabs.addTab(self._build_tickets_tab(), "Tickets")
        tabs.addTab(self._build_inventory_tab(), "Inventory")
        tabs.addTab(self._build_boards_tab(), "Boards")
        tabs.addTab(self._build_chips_tab(), "Chips")
        tabs.addTab(self._build_logging_tab(), "Logging")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

        self.rescan_devices()

    # --- Devices ---------------------------------------------------------

    def _build_devices_tab(self) -> QWidget:
        self.scope_combo = QComboBox()
        # The scope's resolution (#247), from the modes the chosen camera lists.
        self.scope_resolution = QComboBox()
        self.scope_resolution.setToolTip(
            "Automatic asks for 1920x1080 when the camera lists it, else the largest "
            "size under that. MJPG at the chosen size."
        )
        self.scope_combo.currentIndexChanged.connect(lambda _i: self._fill_resolutions())
        # The reduced live decode (#349) made optional (#381).
        self.scope_reduced_live = QCheckBox("Decode the live view at reduced size (less CPU)")
        self.scope_reduced_live.setToolTip(
            "On: a 1080p or 4K MJPG camera is decoded at 960x540 for the live view "
            "and the stream, which costs much less CPU and looks softer. "
            "Off: every frame is decoded at full size. "
            "Capture to job is full size either way."
        )
        self.scope_reduced_live.setChecked(self._config.panels.scope.reduced_live)
        self.thermal_combo = QComboBox()
        self.serial_combo = QComboBox()
        self.rescan_button = QPushButton("Rescan")
        self.rescan_button.clicked.connect(self.rescan_devices)

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow("Scope camera", self.scope_combo)
        form.addRow("Resolution", self.scope_resolution)
        form.addRow("", self.scope_reduced_live)
        form.addRow("Thermal camera", self.thermal_combo)
        form.addRow("Instrument port", self.serial_combo)
        # The switch Preferences never had (#264): without it, telemetry could
        # only be turned on by editing the config file.
        self.telemetry_enabled = QCheckBox("Read the instrument (OWON PSU + DMM)")
        self.telemetry_enabled.setChecked(self._config.panels.telemetry.enabled)
        form.addRow("", self.telemetry_enabled)
        rescan_row = QHBoxLayout()
        rescan_row.addWidget(self.rescan_button)
        rescan_row.addStretch(1)
        form.addRow("", rescan_row)
        return widget

    def _fill_resolutions(self) -> None:
        """Offer the chosen scope camera's sizes, keeping the configured one.

        Sizes ride as "WxH" text: Qt doesn't hand a Python tuple back intact.
        """
        scope = self._config.panels.scope
        current = self.scope_resolution.currentData() or f"{scope.width}x{scope.height}"
        device = self.scope_combo.currentData() or ""
        sizes = self._camera_modes(device) if device else []
        combo = self.scope_resolution
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(describe((0, 0)), "0x0")
        for width, height in sizes:
            combo.addItem(describe((width, height)), f"{width}x{height}")
        if current != "0x0" and combo.findData(current) < 0:
            combo.addItem(f"{describe(_size(current))} (configured)", current)
        combo.setCurrentIndex(max(0, combo.findData(current)))
        combo.blockSignals(False)

    @property
    def scope_size(self) -> tuple[int, int]:
        """The chosen scope resolution; (0, 0) is the camera's default."""
        return _size(self.scope_resolution.currentData() or "0x0")

    def rescan_devices(self) -> None:
        """Re-enumerate devices and repopulate the dropdowns."""
        cameras = self._scanner.cameras()
        ports = self._scanner.serial_ports()
        _fill_camera_combo(self.scope_combo, cameras, self._config.panels.scope.device)
        self._fill_resolutions()
        _fill_camera_combo(self.thermal_combo, cameras, self._config.panels.thermal.device)
        _fill_serial_combo(self.serial_combo, ports, self._config.panels.telemetry.port)

    # --- Output ----------------------------------------------------------

    def _feed_combo(self, current: str, placeholder: str, tip: str) -> QComboBox:
        """An editable loopback picker for an extra feed; blank turns it off (#344)."""
        combo = QComboBox()
        combo.setEditable(True)
        combo.lineEdit().setPlaceholderText(f"{placeholder} (blank = off)")
        combo.setToolTip(tip)
        combo.addItem("")
        if self._linux:
            for node in self._loopback_nodes():
                combo.addItem(node.path)
                combo.setItemData(combo.count() - 1, str(node), Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentText(current)
        return combo

    def _build_output_tab(self) -> QWidget:
        out = self._config.output
        self.output_enabled = QCheckBox("Enable virtual camera output")
        self.output_enabled.setChecked(out.enabled)
        # The loopback nodes that exist, to pick from; still editable (#240).
        self.output_device = QComboBox()
        self.output_device.setEditable(True)
        self.output_device.lineEdit().setPlaceholderText("/dev/video10")
        self.output_device.setToolTip("The v4l2loopback node OBS reads benchhud from")
        if self._linux:
            for node in self._loopback_nodes():
                self.output_device.addItem(node.path)
                self.output_device.setItemData(
                    self.output_device.count() - 1, str(node), Qt.ItemDataRole.ToolTipRole
                )
        self.output_device.setCurrentText(out.device)
        # Extra feeds for OBS to lay out itself (#344); blank = off.
        self.scope_feed_device = self._feed_combo(
            out.scope_device, "/dev/video12", "The scope alone, for its own OBS source"
        )
        self.thermal_feed_device = self._feed_combo(
            out.thermal_device,
            "/dev/video13",
            "The thermal alone (colourised), for its own OBS source",
        )
        self.output_width = _spin(1, 7680, out.width)
        self.output_height = _spin(1, 4320, out.height)
        self.output_fps = _spin(1, 60, out.fps)
        self.output_fps.setToolTip(
            "How often the HUD captures, composes and publishes while the output is on. "
            "Lower leaves more CPU for OBS."
        )

        overlay = self._config.telemetry_overlay
        self.overlay_enabled = QCheckBox("Overlay live meter readings on the output")
        self.overlay_enabled.setChecked(overlay.enabled)
        self.overlay_enabled.setToolTip("Burn the power/DMM readout into the streamed frame")
        self.overlay_corner = QComboBox()
        for label, data in _OVERLAY_CORNERS:
            self.overlay_corner.addItem(label, data)
        corner_idx = self.overlay_corner.findData(overlay.corner)
        if corner_idx >= 0:
            self.overlay_corner.setCurrentIndex(corner_idx)
        fit_combo_popup(self.overlay_corner)

        self.overlay_show_psu = QCheckBox("PSU (voltage / current / power / max)")
        self.overlay_show_psu.setChecked(overlay.show_psu)
        self.overlay_show_dmm = QCheckBox("DMM reading")
        self.overlay_show_dmm.setChecked(overlay.show_dmm)
        self.overlay_scale = _ratio_spin(0.3, 4.0, overlay.scale)
        self.overlay_scale.setToolTip("Size multiplier on top of the automatic frame scaling")
        self.overlay_opacity = _ratio_spin(0.1, 1.0, overlay.opacity)
        self.overlay_opacity.setToolTip("Below 1.0 lets the board show through the readout")
        self.overlay_theme = QComboBox()
        for name, look in INSTRUMENT_THEMES.items():
            self.overlay_theme.addItem(look.label, name)
        theme_idx = self.overlay_theme.findData(overlay.theme)
        self.overlay_theme.setCurrentIndex(theme_idx if theme_idx >= 0 else 0)
        self.overlay_theme.setToolTip(
            "How the meter and graph look on stream: the burnt-in overlay and the "
            "meter, graph and instrument browser sources"
        )
        fit_combo_popup(self.overlay_theme)
        self.overlay_layout = QComboBox()
        for label, data in _OVERLAY_LAYOUTS:
            self.overlay_layout.addItem(label, data)
        self.overlay_layout.setToolTip(
            "The four PSU readouts in one row, or in a 2 x 2 grid for a narrower case"
        )
        layout_idx = self.overlay_layout.findData(overlay.layout)
        self.overlay_layout.setCurrentIndex(layout_idx if layout_idx >= 0 else 0)
        fit_combo_popup(self.overlay_layout)

        graph = self._config.graph_overlay
        self.graph_enabled = QCheckBox("Overlay the live power graph (V / A / W) on the output")
        self.graph_enabled.setChecked(graph.enabled)
        self.graph_enabled.setToolTip("Burn the meter's trend chart into the streamed frame")
        self.graph_corner = QComboBox()
        for label, data in _OVERLAY_CORNERS:
            self.graph_corner.addItem(label, data)
        graph_idx = self.graph_corner.findData(graph.corner)
        if graph_idx >= 0:
            self.graph_corner.setCurrentIndex(graph_idx)
        fit_combo_popup(self.graph_corner)
        self.graph_window = _spin(10, 600, round(graph.window_seconds))
        self.graph_window.setSuffix(" s")
        self.graph_window.setToolTip("How much history the on-stream graph shows")
        self.graph_scale = _ratio_spin(0.3, 4.0, graph.scale)
        self.graph_scale.setToolTip(
            "Size multiplier on top of the automatic frame scaling. In the meter "
            "overlay's corner, this sets the graph's height inside the one case"
        )
        self.graph_opacity = _ratio_spin(0.1, 1.0, graph.opacity)
        self.graph_opacity.setToolTip(
            "Below 1.0 lets the board show through. In the meter overlay's corner the "
            "two are one case, drawn at the overlay's opacity instead"
        )

        sources = self._config.browser_sources
        self.browser_sources_enabled = QCheckBox("Serve panels to OBS as Browser sources")
        self.browser_sources_enabled.setChecked(sources.enabled)
        self.browser_sources_enabled.setToolTip(
            "One URL per panel (meter, graph, job) on 127.0.0.1 — "
            "add each to OBS as a Browser source"
        )
        self.browser_sources_port = _spin(1024, 65535, sources.port)

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow(self.output_enabled)
        form.addRow("Loopback device", self.output_device)
        form.addRow("Scope-only feed", self.scope_feed_device)
        form.addRow("Thermal-only feed", self.thermal_feed_device)
        if not self._linux:
            # macOS publishes into OBS's camera extension and Windows through
            # softcam: there's no device path to set, and only the one camera.
            for field in (self.output_device, self.scope_feed_device, self.thermal_feed_device):
                form.setRowVisible(field, False)
        if self._windows:
            # Camera apps only find the virtual camera once it's registered with
            # Windows, which an install for one user can't do (#124).
            self.virtual_camera_state = QLabel()
            self.virtual_camera_state.setWordWrap(True)
            self.virtual_camera_button = QPushButton("Register virtual camera…")
            self.virtual_camera_button.setToolTip(
                "Lets OBS and other camera apps see benchhud. "
                "Windows asks for administrator approval once."
            )
            self.virtual_camera_button.clicked.connect(self.register_virtual_camera)
            camera_row = QHBoxLayout()
            camera_row.addWidget(self.virtual_camera_state, 1)
            camera_row.addWidget(self.virtual_camera_button)
            form.addRow("Windows camera", camera_row)
            self._show_virtual_camera_state()
        form.addRow("Width", self.output_width)
        form.addRow("Height", self.output_height)
        form.addRow("FPS", self.output_fps)
        form.addRow(self.overlay_enabled)
        form.addRow("Overlay position", self.overlay_corner)
        form.addRow("Overlay shows", self.overlay_show_psu)
        form.addRow("", self.overlay_show_dmm)
        form.addRow("Overlay size", self.overlay_scale)
        form.addRow("Overlay opacity", self.overlay_opacity)
        form.addRow("Overlay theme", self.overlay_theme)
        form.addRow("Overlay layout", self.overlay_layout)
        form.addRow(self.graph_enabled)
        form.addRow("Graph position", self.graph_corner)
        form.addRow("Graph history", self.graph_window)
        form.addRow("Graph size", self.graph_scale)
        form.addRow("Graph opacity", self.graph_opacity)
        form.addRow(self.browser_sources_enabled)
        form.addRow("Browser source port", self.browser_sources_port)
        return widget

    def _show_virtual_camera_state(self, note: str = "") -> None:
        current = self._virtual_camera_status()
        text = current.describe()
        self.virtual_camera_state.setText(f"{text}. {note}" if note else text)
        # Nothing to press once it's registered, or with no DLL to register.
        self.virtual_camera_button.setEnabled(not current.ready and current.bundled is not None)

    def register_virtual_camera(self) -> None:
        """Register softcam with Windows (one administrator prompt)."""
        try:
            self._virtual_camera_register()
        except softcam_register.RegistrationError as exc:
            self._show_virtual_camera_state(f"Could not register: {exc.reason}")
            return
        self._show_virtual_camera_state("Press OK to start publishing")

    # --- Tools -----------------------------------------------------------

    def _build_tools_tab(self) -> QWidget:
        self.tools_table = QTableWidget(0, 4)
        self.tools_table.setHorizontalHeaderLabels(["Name", "Command", "Terminal", "OBS scene"])
        self.tools_table.horizontalHeaderItem(3).setToolTip(
            "The OBS scene this tool's window is in. Blank: starting it changes nothing"
        )
        self.tools_table.horizontalHeaderItem(2).setToolTip(
            "A command-line tool: open it in the Terminal panel instead of as a window"
        )
        header = self.tools_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tools_table.verticalHeader().setVisible(False)
        for tool in self._config.tools:
            # Ticked for a known command-line tool even when its entry predates
            # the flag, matching what the Tools pane does with it (#230).
            terminal = tool.terminal or is_command_line(tool.command)
            self._append_tool_row(tool.name, tool.command, terminal, tool.scene)

        # Choosing OBS's scene from the Tools dock (#455).
        obs = self._config.obs
        self.obs_enabled = QCheckBox("Connect to OBS, to choose the scene from the Tools dock")
        self.obs_enabled.setToolTip(
            "Needs OBS's WebSocket server on (Tools → WebSocket Server Settings in OBS)"
        )
        self.obs_enabled.setChecked(obs.enabled)
        self.obs_auto_switch = QCheckBox(
            "Show a tool's scene when it starts, and go back when it exits"
        )
        self.obs_auto_switch.setChecked(obs.auto_switch)
        self.obs_auto_switch.setEnabled(obs.enabled)
        self.obs_enabled.toggled.connect(self.obs_auto_switch.setEnabled)

        self.add_tool_button = QPushButton("Add")
        self.add_tool_button.clicked.connect(lambda: self._append_tool_row("", "", False))
        self.remove_tool_button = QPushButton("Remove")
        self.remove_tool_button.clicked.connect(self._remove_selected_tool)
        self.detect_tools_button = QPushButton("Detect installed…")
        self.detect_tools_button.setToolTip("Scan this system for known bench tools")
        self.detect_tools_button.clicked.connect(self.open_tool_picker)
        self.browse_tool_button = QPushButton("Browse…")
        self.browse_tool_button.setToolTip("Pick an executable from the filesystem")
        self.browse_tool_button.clicked.connect(self.browse_for_tool)

        buttons = QHBoxLayout()
        buttons.addWidget(self.add_tool_button)
        buttons.addWidget(self.remove_tool_button)
        buttons.addStretch(1)
        buttons.addWidget(self.detect_tools_button)
        buttons.addWidget(self.browse_tool_button)

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(self.tools_table)
        layout.addLayout(buttons)
        layout.addWidget(self.obs_enabled)
        layout.addWidget(self.obs_auto_switch)
        return widget

    def _append_tool_row(
        self, name: str, command: str, terminal: bool = False, scene: str = ""
    ) -> None:
        row = self.tools_table.rowCount()
        self.tools_table.insertRow(row)
        self.tools_table.setItem(row, 0, QTableWidgetItem(name))
        self.tools_table.setItem(row, 1, QTableWidgetItem(command))
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        check.setCheckState(Qt.CheckState.Checked if terminal else Qt.CheckState.Unchecked)
        self.tools_table.setItem(row, 2, check)
        self.tools_table.setItem(row, 3, QTableWidgetItem(scene))

    def open_tool_picker(self) -> ToolPickerDialog:
        """Scan for installed tools; add the ticked ones (returned for tests)."""
        dialog = ToolPickerDialog(parent=self)
        dialog.accepted.connect(lambda: self.add_tools(dialog.selected_tools()))
        dialog.open()
        return dialog

    def browse_for_tool(self) -> None:
        """Pick an executable from the filesystem and add it as a tool."""
        path, _ = QFileDialog.getOpenFileName(self, "Select a tool executable")
        if path:
            self.add_tools([ToolConfig(name=Path(path).stem, command=path)])

    def add_tools(self, tools: list[ToolConfig]) -> None:
        """Append tools, skipping ones already in the table (by command)."""
        existing = {_cell(self.tools_table, row, 1) for row in range(self.tools_table.rowCount())}
        for tool in tools:
            if tool.command in existing:
                continue
            self._append_tool_row(tool.name, tool.command, tool.terminal, tool.scene)
            existing.add(tool.command)

    def _remove_selected_tool(self) -> None:
        row = self.tools_table.currentRow()
        if row >= 0:
            self.tools_table.removeRow(row)

    def _collect_tools(self) -> list[ToolConfig]:
        tools = []
        for row in range(self.tools_table.rowCount()):
            name = _cell(self.tools_table, row, 0)
            command = _cell(self.tools_table, row, 1)
            check = self.tools_table.item(row, 2)
            terminal = check is not None and check.checkState() == Qt.CheckState.Checked
            if name and command:
                scene = _cell(self.tools_table, row, 3)
                tools.append(ToolConfig(name=name, command=command, terminal=terminal, scene=scene))
        return tools

    # --- Logging ---------------------------------------------------------

    def _build_faults_tab(self) -> QWidget:
        faults = self._config.faults
        self.fault_auto_log = QCheckBox("Auto-log over-current faults to the selected job")
        self.fault_auto_log.setChecked(faults.auto_log)
        self.fault_threshold = QDoubleSpinBox()
        self.fault_threshold.setRange(0.0, 100.0)
        self.fault_threshold.setDecimals(2)
        self.fault_threshold.setSingleStep(0.1)
        self.fault_threshold.setSuffix(" A")
        self.fault_threshold.setValue(faults.current_threshold_a)
        self.fault_threshold.setToolTip("A note is logged when the current first crosses this")

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow(self.fault_auto_log)
        form.addRow("Current threshold", self.fault_threshold)
        return widget

    def _build_terminal_tab(self) -> QWidget:
        term = self._config.terminal
        # Shown and applied on OK; generated now so the link can be copied into
        # OBS before the first launch with sharing on.
        self._share_token = term.share_token or secrets.token_urlsafe(18)
        self.terminal_enabled = QCheckBox("Show a terminal panel (your shell, inside benchhud)")
        self.terminal_enabled.setChecked(term.enabled)
        self.terminal_shell = QLineEdit(term.shell)
        self.terminal_shell.setPlaceholderText(f"{login_shell()[0]} (your login shell)")
        self.terminal_share = QCheckBox("Also show it on stream, read-only (OBS Browser source)")
        self.terminal_share.setChecked(term.share)
        self.terminal_share.setToolTip(
            "Everything that scrolls past goes on air. Use the panel's Pause stream "
            "button before showing anything private."
        )
        self.terminal_share_url = QLineEdit()
        self.terminal_share_url.setReadOnly(True)
        self.terminal_share_url.setToolTip("Add this to OBS as a Browser source")
        self.browser_sources_port.valueChanged.connect(self._refresh_share_url)
        new_link = QPushButton("New link")
        new_link.setToolTip("Make a new stream link; the old one stops working")
        new_link.clicked.connect(self.regenerate_share_token)
        link_row = QHBoxLayout()
        link_row.addWidget(self.terminal_share_url, stretch=1)
        link_row.addWidget(new_link)
        self._refresh_share_url()

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        if not TERMINAL_SUPPORTED:
            form.addRow(QLabel("The terminal isn't available on this platform."))
            self.terminal_enabled.setEnabled(False)
        form.addRow(self.terminal_enabled)
        form.addRow("Shell", self.terminal_shell)
        form.addRow(self.terminal_share)
        form.addRow("Stream link", link_row)
        note = QLabel(
            "The stream view only shows output: nobody can type through it. It runs "
            "on the browser-source port, loopback only."
        )
        note.setWordWrap(True)
        form.addRow(note)
        return widget

    def regenerate_share_token(self) -> None:
        """New stream link; the old one stops working once OK is pressed."""
        self._share_token = secrets.token_urlsafe(18)
        self._refresh_share_url()

    def _refresh_share_url(self) -> None:
        port = self.browser_sources_port.value()
        self.terminal_share_url.setText(
            f"http://127.0.0.1:{port}/terminal?token={self._share_token}"
        )
        self.terminal_share_url.setCursorPosition(0)  # show where it starts

    def _build_tickets_tab(self) -> QWidget:
        intake = self._config.intake
        self.intake_base_url = QLineEdit(intake.base_url)
        self.intake_base_url.setPlaceholderText("http://intake.repair-bench:8000")
        self.intake_token = QLineEdit(intake.token)
        self.intake_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.intake_token.setPlaceholderText("intake API token")

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow("Intake base URL", self.intake_base_url)
        form.addRow("API token", self.intake_token)
        self.intake_find, self.intake_found = self._add_find_row(
            form, INTAKE, self.intake_base_url, self.intake_token
        )
        return widget

    def _build_inventory_tab(self) -> QWidget:
        inventory = self._config.inventory
        self.inventory_base_url = QLineEdit(inventory.base_url)
        self.inventory_base_url.setPlaceholderText("http://bench-parts.local:8000")
        self.inventory_token = QLineEdit(inventory.token)
        self.inventory_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.inventory_token.setPlaceholderText("bench-parts API token")

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow("bench-parts base URL", self.inventory_base_url)
        form.addRow("API token", self.inventory_token)
        self.inventory_find, self.inventory_found = self._add_find_row(
            form, PARTS, self.inventory_base_url, self.inventory_token
        )
        return widget

    def _add_find_row(
        self, form: QFormLayout, app: str, url: QLineEdit, token: QLineEdit
    ) -> tuple[QPushButton, QLabel]:
        """A button that looks for ``app`` on this machine and fills in its URL."""
        button = QPushButton("Find on this machine")
        button.setToolTip(
            f"Looks for {app} on this computer and fills in its address. "
            "The token still comes from you."
        )
        found = QLabel("")
        found.setWordWrap(True)
        button.clicked.connect(lambda: self.find_service(app, url, token, found))
        form.addRow("", button)
        form.addRow("", found)
        return button, found

    def find_service(self, app: str, url: QLineEdit, token: QLineEdit, found: QLabel) -> None:
        service = self._find_service(app)
        if service is None:
            found.setText(
                f"No {app} answered on this machine. If it runs somewhere else, "
                "type its address above."
            )
            return
        url.setText(service.base_url)
        version = f" {service.version}" if service.version else ""
        if token.text().strip():
            found.setText(f"Found {app}{version} at {service.base_url}.")
            return
        found.setText(
            f"Found {app}{version} at {service.base_url}. Paste its API token above, "
            "or quit benchhud and run bench-setup, which fills in both."
        )
        token.setFocus()

    def _build_boards_tab(self) -> QWidget:
        boards = self._config.boards
        self.boards_library_dir = QLineEdit(boards.library_dir)
        self.boards_library_dir.setPlaceholderText("~/boards")
        self.boards_browse_button = QPushButton("Browse…")
        self.boards_browse_button.clicked.connect(self.browse_for_board_library)
        self.boards_extensions = QLineEdit(", ".join(boards.extensions))
        self.boards_extensions.setToolTip("Comma-separated board-view formats")
        self.boards_schematic_extensions = QLineEdit(", ".join(boards.schematic_extensions))
        self.boards_schematic_extensions.setToolTip(
            "Schematic formats filed next to the board (same name)"
        )
        self.boards_viewer = QComboBox()
        for label, data in _BOARD_VIEWERS:
            self.boards_viewer.addItem(label, data)
        viewer_idx = self.boards_viewer.findData(boards.viewer)
        if viewer_idx >= 0:
            self.boards_viewer.setCurrentIndex(viewer_idx)
        self.boards_viewer.setToolTip("Which viewer 'Open board' launches")
        fit_combo_popup(self.boards_viewer)

        row = QHBoxLayout()
        row.addWidget(self.boards_library_dir, stretch=1)
        row.addWidget(self.boards_browse_button)

        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow("Board library", row)
        form.addRow("Board formats", self.boards_extensions)
        form.addRow("Schematic formats", self.boards_schematic_extensions)
        form.addRow("Open board in", self.boards_viewer)
        return widget

    def browse_for_board_library(self) -> None:
        """Pick the board-view library directory."""
        path = QFileDialog.getExistingDirectory(self, "Select the board library folder")
        if path:
            self.boards_library_dir.setText(path)

    # --- Chips -----------------------------------------------------------

    def _build_chips_tab(self) -> QWidget:
        # What reading each folder came to, by the folder as typed; and the
        # folders a worker is reading right now.
        self._chip_reports: dict[str, LoadReport] = {}
        self._chip_checking: set[str] = set()
        # Goes up with every "Check again", so an answer to an older question
        # isn't taken for an answer to the new one.
        self._chip_round = 0
        self._chips_filling = False
        self._chip_folder_checked.connect(self._on_chip_folder_checked)

        self.chips_table = QTableWidget(0, 5)
        self.chips_table.setHorizontalHeaderLabels(["Name", "Folder", "On", "On air", "Loaded"])
        self.chips_table.horizontalHeaderItem(_CHIP_NAME).setToolTip(
            "Shown beside every value this source supplies"
        )
        self.chips_table.horizontalHeaderItem(_CHIP_FOLDER).setToolTip(
            "A chip-data checkout, a build of one, or a private overlay"
        )
        self.chips_table.horizontalHeaderItem(_CHIP_ON).setToolTip(
            "Untick to leave a source out without deleting it"
        )
        self.chips_table.horizontalHeaderItem(_CHIP_ON_AIR).setToolTip(
            "Untick to keep a source out of the HUD window: off the Chip panel, which"
            " is stream output, and off the inventory row. Find chip still uses it"
        )
        self.chips_table.horizontalHeaderItem(_CHIP_LOADED).setToolTip(
            "What reading the folder comes to now. The HUD reads it again when you press OK"
        )
        header = self.chips_table.horizontalHeader()
        header.setSectionResizeMode(_CHIP_NAME, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_CHIP_FOLDER, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_CHIP_ON, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_CHIP_ON_AIR, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_CHIP_LOADED, QHeaderView.ResizeMode.Stretch)
        self.chips_table.verticalHeader().setVisible(False)
        self.chips_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.chips_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)

        self.chips_order_note = QLabel(
            "Read in this order. Where two sources disagree about a chip, the one higher"
            " up wins and the other is kept as a conflict — so a private overlay goes"
            " above the community data. Untick On air to keep a source off the Chip"
            " panel, which is stream output, and off the inventory row; Find chip still"
            " uses it."
        )
        self.chips_order_note.setWordWrap(True)
        self.chips_on_air_note = QLabel(NO_SOURCE_ON_AIR)
        self.chips_on_air_note.setWordWrap(True)
        self.chips_on_air_note.setVisible(False)

        self.add_chip_source_button = QPushButton("Add")
        self.add_chip_source_button.clicked.connect(self.add_chip_source)
        self.remove_chip_source_button = QPushButton("Remove")
        self.remove_chip_source_button.clicked.connect(self.remove_chip_source)
        self.chip_source_up_button = QPushButton("Move up")
        self.chip_source_up_button.clicked.connect(lambda: self.move_chip_source(-1))
        self.chip_source_down_button = QPushButton("Move down")
        self.chip_source_down_button.clicked.connect(lambda: self.move_chip_source(1))
        self.browse_chip_folder_button = QPushButton("Browse…")
        self.browse_chip_folder_button.setToolTip("Pick the folder for the selected source")
        self.browse_chip_folder_button.clicked.connect(self.browse_for_chip_folder)
        self.check_chip_sources_button = QPushButton("Check again")
        self.check_chip_sources_button.setToolTip(
            "Read the folders again, to see what OK would load"
        )
        self.check_chip_sources_button.clicked.connect(self.check_chip_sources)

        buttons = QHBoxLayout()
        buttons.addWidget(self.add_chip_source_button)
        buttons.addWidget(self.remove_chip_source_button)
        buttons.addWidget(self.chip_source_up_button)
        buttons.addWidget(self.chip_source_down_button)
        buttons.addStretch(1)
        buttons.addWidget(self.browse_chip_folder_button)
        buttons.addWidget(self.check_chip_sources_button)

        # Where the documents themselves are kept. A chip source lists a
        # document by fingerprint and never holds the file.
        self.chips_datasheet_dir = QLineEdit(self._config.chips.datasheet_dir)
        self.chips_datasheet_dir.setPlaceholderText("~/datasheets")
        self.chips_datasheet_dir.setToolTip(
            "Where you keep datasheets. A chip's documents are looked for here:"
            " by hash, then by name"
        )
        self.browse_datasheet_dir_button = QPushButton("Browse…")
        self.browse_datasheet_dir_button.setToolTip("Pick the datasheet folder")
        self.browse_datasheet_dir_button.clicked.connect(self.browse_for_datasheet_dir)
        datasheets = QHBoxLayout()
        datasheets.addWidget(QLabel("Datasheets"))
        datasheets.addWidget(self.chips_datasheet_dir, stretch=1)
        datasheets.addWidget(self.browse_datasheet_dir_button)

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(self.chips_order_note)
        layout.addWidget(self.chips_table)
        layout.addWidget(self.chips_on_air_note)
        layout.addLayout(buttons)
        layout.addLayout(datasheets)

        self._set_chip_rows(
            [
                _ChipRow(c.name, c.path, c.enabled, c.on_air, c.kind)
                for c in self._config.chips.sources
            ]
        )
        self.chips_table.itemChanged.connect(self._on_chip_cell_changed)
        return widget

    def _chip_ticked(self, row: int, column: int) -> bool:
        """Whether a row's tick box is ticked. A box that isn't there isn't."""
        check = self.chips_table.item(row, column)
        return check is not None and check.checkState() == Qt.CheckState.Checked

    def _chip_rows(self) -> list[_ChipRow]:
        """Every row, top to bottom."""
        rows = []
        for row in range(self.chips_table.rowCount()):
            name_item = self.chips_table.item(row, _CHIP_NAME)
            kind = name_item.data(Qt.ItemDataRole.UserRole) if name_item is not None else None
            rows.append(
                _ChipRow(
                    _cell(self.chips_table, row, _CHIP_NAME),
                    _cell(self.chips_table, row, _CHIP_FOLDER),
                    self._chip_ticked(row, _CHIP_ON),
                    self._chip_ticked(row, _CHIP_ON_AIR),
                    kind or KIND_DIR,
                )
            )
        return rows

    def _set_chip_rows(self, rows: list[_ChipRow], select: int = -1) -> None:
        """Fill the table from ``rows``, then say what each one loaded."""
        self._chips_filling = True
        try:
            self.chips_table.setRowCount(0)
            for name, folder, on, on_air, kind in rows:
                row = self.chips_table.rowCount()
                self.chips_table.insertRow(row)
                name_item = QTableWidgetItem(name)
                # The kind rides along unseen, so an entry of a kind this
                # version doesn't read is saved back as it was.
                name_item.setData(Qt.ItemDataRole.UserRole, kind)
                self.chips_table.setItem(row, _CHIP_NAME, name_item)
                self.chips_table.setItem(row, _CHIP_FOLDER, QTableWidgetItem(folder))
                # Selectable but not editable, so a selected row is lit all the
                # way across.
                look = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                # On air is ticked for a plain True and nothing else — the
                # same rule the builder uses, so the box never claims more.
                for column, ticked in ((_CHIP_ON, on), (_CHIP_ON_AIR, on_air is True)):
                    check = QTableWidgetItem()
                    check.setFlags(look | Qt.ItemFlag.ItemIsUserCheckable)
                    check.setCheckState(
                        Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked
                    )
                    self.chips_table.setItem(row, column, check)
                loaded = QTableWidgetItem()
                loaded.setFlags(look)
                self.chips_table.setItem(row, _CHIP_LOADED, loaded)
        finally:
            self._chips_filling = False
        if 0 <= select < self.chips_table.rowCount():
            self.chips_table.setCurrentCell(select, _CHIP_NAME)
        self._show_chip_status()

    def _show_chip_status(self) -> None:
        """Write the Loaded column, starting a read for any folder not yet read."""
        unread: list[str] = []
        used = on_air = 0
        self._chips_filling = True
        try:
            taken: set[str] = set()
            for row, chip_row in enumerate(self._chip_rows()):
                item = self.chips_table.item(row, _CHIP_LOADED)
                # Under the name it will be saved with, so the column agrees
                # with what OK does.
                entry = chip_row.entry()
                folder = chip_row.folder
                reason = left_out(entry, taken)
                if reason is not None:
                    text, tip = f"Left out: {reason}", ""
                else:
                    taken.add(name_key(entry.name))
                    used += 1
                    on_air += entry.on_air
                    report = self._chip_reports.get(folder)
                    if report is None:
                        text, tip = "Checking…", ""
                        unread.append(folder)
                    else:
                        text, tip = describe_load(report)
                item.setText(text)
                item.setToolTip(tip)
        finally:
            self._chips_filling = False
        self.chips_on_air_note.setVisible(used > 0 and on_air == 0)
        # Only once the column is written: an answer can come straight back,
        # and it rewrites the column itself.
        for folder in unread:
            self._check_chip_folder(folder)

    def _check_chip_folder(self, folder: str) -> None:
        """Read ``folder`` on a worker; the answer comes back as a signal."""
        if folder in self._chip_checking or folder in self._chip_reports:
            return
        self._chip_checking.add(folder)
        probe, checked, asked_in = self._chip_probe, self._chip_folder_checked, self._chip_round

        def job() -> None:
            try:
                report = probe(folder)
            except Exception as exc:  # a probe is meant not to raise; say so if one does
                report = LoadReport(problems=(f"reading {folder} failed: {exc}",))
            if not isinstance(report, LoadReport):
                report = LoadReport(problems=(f"reading {folder} gave no answer",))
            # The dialog may have closed while the folder was being read.
            with contextlib.suppress(RuntimeError):
                checked.emit(asked_in, folder, report)

        try:
            self._run_in_background(job)
        except Exception as exc:
            # No worker to be had. Say so in the row, or it would read
            # "Checking…" for good.
            self._chip_checking.discard(folder)
            self._chip_reports[folder] = LoadReport(
                problems=(f"couldn't start reading {folder}: {exc}",)
            )
            self._show_chip_status()

    def _on_chip_folder_checked(self, asked_in: int, folder: str, report: object) -> None:
        if asked_in != self._chip_round or not isinstance(report, LoadReport):
            return  # an answer from before "Check again"
        self._chip_checking.discard(folder)
        self._chip_reports[folder] = report
        self._show_chip_status()

    def _on_chip_cell_changed(self, _item: QTableWidgetItem) -> None:
        if not self._chips_filling:
            self._show_chip_status()

    def add_chip_source(self) -> None:
        """Add an empty source at the bottom — the lowest precedence."""
        rows = self._chip_rows()
        rows.append(_ChipRow())
        self._set_chip_rows(rows, select=len(rows) - 1)

    def remove_chip_source(self) -> None:
        row = self.chips_table.currentRow()
        rows = self._chip_rows()
        if 0 <= row < len(rows):
            del rows[row]
            self._set_chip_rows(rows, select=min(row, len(rows) - 1))

    def move_chip_source(self, by: int) -> None:
        """Move the selected source up (``-1``) or down (``1``) the order."""
        row = self.chips_table.currentRow()
        rows = self._chip_rows()
        target = row + by
        if 0 <= row < len(rows) and 0 <= target < len(rows):
            rows[row], rows[target] = rows[target], rows[row]
            self._set_chip_rows(rows, select=target)

    def browse_for_chip_folder(self) -> None:
        """Pick a folder for the selected source, or for a new one if none is."""
        path = QFileDialog.getExistingDirectory(self, "Select a chip data folder")
        if not path:
            return
        rows = self._chip_rows()
        row = self.chips_table.currentRow()
        if not 0 <= row < len(rows):
            rows.append(_ChipRow())
            row = len(rows) - 1
        picked = rows[row]
        rows[row] = picked._replace(name=picked.name or Path(path).name, folder=path)
        self._set_chip_rows(rows, select=row)

    def browse_for_datasheet_dir(self) -> None:
        """Pick the folder datasheets are kept in."""
        path = QFileDialog.getExistingDirectory(self, "Select the datasheet folder")
        if path:
            self.chips_datasheet_dir.setText(path)

    def check_chip_sources(self) -> None:
        """Forget what every folder came to and read them all again.

        A read still under way was started before the click, so its answer is
        dropped when it arrives and the folder is read afresh.
        """
        self._chip_round += 1
        self._chip_reports.clear()
        self._chip_checking.clear()
        self._show_chip_status()

    def _collect_chip_sources(self) -> list[ChipSourceConfig]:
        # A row added and left empty isn't a source.
        return [row.entry() for row in self._chip_rows() if row.name or row.folder]

    def _build_logging_tab(self) -> QWidget:
        self.logging_combo = QComboBox()
        self.logging_combo.addItems(_LOG_LEVELS)
        self.logging_combo.setCurrentText(self._config.shell.logging.level)
        fit_combo_popup(self.logging_combo)
        widget = QWidget()
        form = QFormLayout(widget)
        grow_fields(form)
        form.addRow("Level", self.logging_combo)
        return widget

    # --- Apply -----------------------------------------------------------

    def accept(self) -> None:
        self.apply_to_config()
        if self._on_save is not None:
            self._on_save(self._config)
        super().accept()

    def apply_to_config(self) -> None:
        """Write the dialog's current values back into the config object."""
        # currentData() is None when a combo is empty — keep the field a string.
        self._config.panels.scope.device = self.scope_combo.currentData() or ""
        width, height = self.scope_size
        self._config.panels.scope.width = width
        self._config.panels.scope.height = height
        self._config.panels.scope.reduced_live = self.scope_reduced_live.isChecked()
        self._config.panels.thermal.device = self.thermal_combo.currentData() or ""
        # Picking a thermal camera is what turns thermal on; "(none)" turns it off.
        self._config.panels.thermal.enabled = bool(self._config.panels.thermal.device)
        self._config.panels.telemetry.port = self.serial_combo.currentData() or ""
        self._config.panels.telemetry.enabled = self.telemetry_enabled.isChecked()

        self._config.output.enabled = self.output_enabled.isChecked()
        self._config.output.device = self.output_device.currentText().strip()
        self._config.output.scope_device = self.scope_feed_device.currentText().strip()
        self._config.output.thermal_device = self.thermal_feed_device.currentText().strip()
        self._config.output.width = self.output_width.value()
        self._config.output.height = self.output_height.value()
        self._config.output.fps = self.output_fps.value()

        self._config.telemetry_overlay.enabled = self.overlay_enabled.isChecked()
        self._config.telemetry_overlay.corner = self.overlay_corner.currentData() or "bottom-left"
        self._config.telemetry_overlay.show_psu = self.overlay_show_psu.isChecked()
        self._config.telemetry_overlay.show_dmm = self.overlay_show_dmm.isChecked()
        self._config.telemetry_overlay.scale = self.overlay_scale.value()
        self._config.telemetry_overlay.opacity = self.overlay_opacity.value()
        self._config.telemetry_overlay.theme = self.overlay_theme.currentData() or DEFAULT_THEME
        self._config.telemetry_overlay.layout = self.overlay_layout.currentData() or DEFAULT_LAYOUT
        self._config.graph_overlay.enabled = self.graph_enabled.isChecked()
        self._config.graph_overlay.corner = self.graph_corner.currentData() or "bottom-right"
        self._config.graph_overlay.window_seconds = float(self.graph_window.value())
        self._config.graph_overlay.scale = self.graph_scale.value()
        self._config.graph_overlay.opacity = self.graph_opacity.value()
        self._config.browser_sources.enabled = self.browser_sources_enabled.isChecked()
        self._config.browser_sources.port = self.browser_sources_port.value()
        self._config.terminal.enabled = self.terminal_enabled.isChecked()
        self._config.terminal.shell = self.terminal_shell.text().strip()
        self._config.terminal.share = self.terminal_share.isChecked()
        self._config.terminal.share_token = self._share_token

        self._config.faults.auto_log = self.fault_auto_log.isChecked()
        self._config.faults.current_threshold_a = self.fault_threshold.value()

        self._config.intake.base_url = self.intake_base_url.text().strip()
        self._config.intake.token = self.intake_token.text().strip()

        self._config.inventory.base_url = self.inventory_base_url.text().strip()
        self._config.inventory.token = self.inventory_token.text().strip()

        self._config.boards.library_dir = self.boards_library_dir.text().strip()
        self._config.boards.extensions = _parse_extensions(self.boards_extensions.text()) or list(
            DEFAULT_EXTENSIONS
        )
        self._config.boards.schematic_extensions = _parse_extensions(
            self.boards_schematic_extensions.text()
        ) or ["pdf"]
        self._config.boards.viewer = self.boards_viewer.currentData() or "auto"

        self._config.chips.sources = self._collect_chip_sources()
        self._config.chips.datasheet_dir = self.chips_datasheet_dir.text().strip()

        self._config.shell.logging.level = self.logging_combo.currentText()
        self._config.tools = self._collect_tools()
        self._config.obs.enabled = self.obs_enabled.isChecked()
        self._config.obs.auto_switch = self.obs_auto_switch.isChecked()


def _fill_camera_combo(combo: QComboBox, cameras: list[CameraDevice], current: str) -> None:
    combo.clear()
    combo.addItem("(none)", "")
    selected = 0 if not current else -1
    for cam in cameras:
        shown = cam.identifier
        if shown.startswith(BY_ID_DIR):
            # The stable name is long; the node it points at today is enough to show.
            shown = os.path.basename(os.path.realpath(shown)) or shown
        combo.addItem(f"{cam.label} ({shown})", cam.identifier)
        combo.setItemData(combo.count() - 1, cam.identifier, Qt.ItemDataRole.ToolTipRole)
        if same_device(cam.identifier, current):
            selected = combo.count() - 1
    if current and selected < 0:
        combo.addItem(f"{current} (not connected right now)", current)
        selected = combo.count() - 1
    if selected >= 0:
        combo.setCurrentIndex(selected)
    fit_combo_popup(combo)


def _fill_serial_combo(combo: QComboBox, ports: list[SerialDevice], current: str) -> None:
    combo.clear()
    selected = -1
    for port in ports:
        combo.addItem(f"{port.description} ({port.device})", port.device)
        if same_device(port.device, current):
            selected = combo.count() - 1
    if current and selected < 0:
        combo.addItem(f"{current} (not connected right now)", current)
        selected = combo.count() - 1
    if selected >= 0:
        combo.setCurrentIndex(selected)
    fit_combo_popup(combo)


def _chip_source_name(name: str, folder: str) -> str:
    """The name a chip source row is saved under: its own, else its folder's."""
    if name or not folder:
        return name
    return Path(folder).name or "chips"


def describe_load(report: LoadReport) -> tuple[str, str]:
    """``(what to show, tooltip)`` for what reading a chip folder came to."""
    chips = "1 chip" if report.chips == 1 else f"{report.chips} chips"
    notes = len(report.problems)
    if report.read_from == FROM_INDEX:
        text = f"{chips}, from the built index"
    elif report.read_from == FROM_FILES:
        text = f"{chips}, from the chip files"
    else:
        why = report.problems[0] if report.problems else "nothing there to read"
        return f"Nothing loaded: {why}", "\n".join(report.problems)
    if notes:
        text += " — 1 note" if notes == 1 else f" — {notes} notes"
    return text, "\n".join([str(report.origin), *report.problems])


def _parse_extensions(text: str) -> list[str]:
    """Comma-separated formats → normalised list (``".PDF, brd"`` → ``["pdf", "brd"]``)."""
    return [part.strip().lstrip(".").lower() for part in text.split(",") if part.strip()]


def _cell(table: QTableWidget, row: int, col: int) -> str:
    item = table.item(row, col)
    return item.text().strip() if item is not None else ""


def _ratio_spin(lo: float, hi: float, value: float) -> QDoubleSpinBox:
    """A 0.1-step float spin for size/opacity ratios."""
    spin = QDoubleSpinBox()
    spin.setRange(lo, hi)
    spin.setDecimals(2)
    spin.setSingleStep(0.1)
    spin.setValue(value)
    return spin


def _spin(lo: int, hi: int, value: int) -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(lo, hi)
    spin.setValue(value)
    return spin


def _size(text: str) -> tuple[int, int]:
    width, _, height = text.partition("x")
    try:
        return int(width), int(height)
    except ValueError:
        return 0, 0
