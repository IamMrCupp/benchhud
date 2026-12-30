"""Power / DMM meter panel — a bench-instrument-style numeric readout.

Echoes the bench PSU/DMM's own on-screen overlay: a DMM header (mode + big
reading + unit) and a cyan LCD-style 2x2 grid (voltage / current / power / max
current, with peak-hold) with the live V/A/W trend chart beneath it, so the
whole thing reads as one instrument. Fed from a :class:`TelemetrySnapshot`;
render-only, testable offscreen. The numeric readouts use the bundled DSEG
7-segment font (see :mod:`benchhud.shell.fonts`), falling back to monospace.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from benchhud.instruments.telemetry import TelemetrySnapshot
from benchhud.overlay.telemetry import CELL_TINT
from benchhud.palette import palette, shade, tint
from benchhud.shell.fonts import seven_segment_family
from benchhud.shell.panel import PANEL_MARGINS, Panel
from benchhud.shell.panels.signature_bar import SignatureBar
from benchhud.shell.panels.supply_controls import SupplyControls
from benchhud.shell.power_chart import PowerChart

_PLACEHOLDER = "—"

# Best-effort DMM unit from the OWON mode token, for readings that come
# without one (blank when unknown). The SPM8104 reports ``VOLT:DC`` and
# ``DIOD`` (#283); the short forms are kept for older meters.
_DMM_UNITS = {
    "CONT": "Ω",
    "RES": "Ω",
    "OHM": "Ω",
    "VOLT:DC": "V",
    "VOLT:AC": "V",
    "CURR:DC": "A",
    "CURR:AC": "A",
    "DIOD": "V",
    "VDC": "V",
    "VAC": "V",
    "ADC": "A",
    "AAC": "A",
    "DIODE": "V",
    "CAP": "F",
    "FREQ": "Hz",
    "TEMP": "°C",
}

# Fallback digit stack when the bundled 7-segment font isn't available.
_MONO_STACK = '"Menlo","Monaco","Consolas","DejaVu Sans Mono",monospace'


def _lcd_font_family(seven_segment_family: str | None) -> str:
    """The digit font stack, leading with the 7-segment face when we have it."""
    if seven_segment_family:
        return f'"{seven_segment_family}",{_MONO_STACK}'
    return _MONO_STACK


def _build_style(seven_segment_family: str | None) -> str:
    """The meter stylesheet, with the numeric readouts in the LCD font."""
    lcd = _lcd_font_family(seven_segment_family)
    return f"""
QFrame#meterHeader {{
    background: #f4fbfc; border: 1px solid #4f97a8; border-radius: 4px;
}}
QFrame#meterCell {{
    background: #86cddf; border: 1px solid #4f97a8; border-radius: 4px;
}}
/* Labels must be transparent so the cyan cell shows through — otherwise the
   global dark theme paints their background dark and the digits vanish. */
QLabel#meterCaption {{ color: #0a3a45; background: transparent; font-size: 8pt; }}
QLabel#meterValue {{
    color: #062028; background: transparent; font-weight: bold; font-size: 16pt;
    font-family: {lcd};
}}
QLabel#meterMode {{ color: #2f6472; background: transparent; font-size: 9pt; }}
QLabel#meterPrimary {{
    color: #062028; background: transparent; font-weight: bold; font-size: 18pt;
    font-family: {lcd};
}}
QLabel#meterUnit {{ color: #2f6472; background: transparent; font-size: 11pt; }}
"""


class PowerPanel(Panel):
    panel_id = "power"
    panel_title = "Meter"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._max_current = 0.0
        self._last_snapshot: TelemetrySnapshot | None = None
        self.setStyleSheet(_build_style(seven_segment_family()))
        # No explicit minimum width: the cells carry their own, and the layout's
        # minimum is the truthful one. A fixed number below it let the scroll
        # area squeeze the supply controls until "Output OFF" was cut (#230).

        self.chart = PowerChart()
        self.chart.setMinimumHeight(150)

        # Setpoints, output and DMM mode (#164). Requests only; the main window
        # runs them through the instrument session.
        self.supply = SupplyControls()
        self.signature = SignatureBar()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.addWidget(self._build_header())
        layout.addWidget(self._build_grid())
        layout.addWidget(self.supply)
        layout.addWidget(self.signature)
        layout.addWidget(self.chart, stretch=1)

    def _build_header(self) -> QWidget:
        self._dmm_mode = QLabel("DMM")
        self._dmm_mode.setObjectName("meterMode")
        self._dmm_value = QLabel(_PLACEHOLDER)
        self._dmm_value.setObjectName("meterPrimary")
        self._dmm_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._dmm_value.setMinimumHeight(34)
        self._dmm_unit = QLabel("")
        self._dmm_unit.setObjectName("meterUnit")

        frame = QFrame()
        frame.setObjectName("meterHeader")
        frame.setMinimumHeight(52)
        row = QHBoxLayout(frame)
        row.addWidget(self._dmm_mode)
        row.addStretch(1)
        row.addWidget(self._dmm_value)
        row.addStretch(1)
        row.addWidget(self._dmm_unit)
        return frame

    def _build_grid(self) -> QWidget:
        self._v_value = _cell_value()
        self._a_value = _cell_value()
        self._w_value = _cell_value()
        self._max_value = _cell_value()

        self._reset_max_button = QPushButton("Reset max")
        self._reset_max_button.clicked.connect(self.reset_max)

        widget = QWidget()
        grid = QGridLayout(widget)
        colours = palette()
        grid.addWidget(_cell("VOLTAGE (V)", self._v_value, colour=colours.voltage), 0, 0)
        grid.addWidget(_cell("CURRENT (A)", self._a_value, colour=colours.current), 0, 1)
        grid.addWidget(_cell("POWER (W)", self._w_value, colour=colours.power), 1, 0)
        grid.addWidget(
            _cell(
                "MAX CURRENT (A)",
                self._max_value,
                self._reset_max_button,
                colour=colours.max_current,
            ),
            1,
            1,
        )
        return widget

    def add_reading(self, voltage: float, current: float, t: float = 0.0) -> None:
        """Update the numeric readouts and append the reading to the trend chart."""
        self._max_current = max(self._max_current, current)
        self.chart.add_reading(voltage, current, t)
        # Digits only — the LCD font has no true V/A/W glyphs, and the cell
        # caption already names the unit. Decimals match the OWON display
        # (V/A/max 2dp, W 1dp).
        self._v_value.setText(f"{voltage:.2f}")
        self._a_value.setText(f"{current:.2f}")
        self._w_value.setText(f"{voltage * current:.1f}")
        self._max_value.setText(f"{self._max_current:.2f}")

    def update_from_snapshot(self, snapshot: TelemetrySnapshot, t: float = 0.0) -> None:
        """Update the DMM header and, when PSU V+I are present, the numeric grid."""
        self._last_snapshot = snapshot
        self._update_dmm(snapshot)
        if snapshot.voltage is not None and snapshot.current is not None:
            self.add_reading(snapshot.voltage, snapshot.current, t)

    def reset_max(self) -> None:
        """Clear the peak-hold max current."""
        self._max_current = 0.0
        self._max_value.setText(f"{self._max_current:.2f}")

    def _update_dmm(self, snapshot: TelemetrySnapshot) -> None:
        if not snapshot.ok:
            self._dmm_mode.setText("DMM")
            self._dmm_value.setText("ERR")
            self._dmm_unit.setText("")
            return
        dmm = snapshot.dmm
        if dmm is None:
            return
        self._dmm_mode.setText(dmm.mode or "DMM")
        if dmm.value is not None:
            self._dmm_value.setText(f"{dmm.value:g}")
        else:
            self._dmm_value.setText(dmm.status or _PLACEHOLDER)
        self._dmm_unit.setText(dmm.unit or _DMM_UNITS.get(dmm.mode.upper(), ""))

    @property
    def last_snapshot(self) -> TelemetrySnapshot | None:
        """The most recent telemetry snapshot (for capture-to-job)."""
        return self._last_snapshot

    # Read-only accessors for tests.
    @property
    def voltage_text(self) -> str:
        return self._v_value.text()

    @property
    def current_text(self) -> str:
        return self._a_value.text()

    @property
    def power_text(self) -> str:
        return self._w_value.text()

    @property
    def max_current_text(self) -> str:
        return self._max_value.text()

    @property
    def dmm_text(self) -> str:
        return self._dmm_value.text()

    @property
    def dmm_unit_text(self) -> str:
        return self._dmm_unit.text()

    @property
    def dmm_mode_text(self) -> str:
        return self._dmm_mode.text()


# Point sizes must track the QSS rules above — they're what the labels actually
# render at, and we size the cells from them so digits are never clipped.
_VALUE_PT = 16
_CAPTION_PT = 8
# Worst case the meter can show: a sign, three integer digits, two decimals.
# Digits only now — the unit lives in the caption (the LCD font has no V/A/W).
_WIDEST_VALUE = "-000.00"
_WIDEST_CAPTION = "MAX CURRENT (A)"


def _text_width(
    text: str, point_size: int, *, bold: bool = False, family: str | None = None
) -> int:
    font = QFont()
    if family:
        font.setFamily(family)
    font.setPointSize(point_size)
    font.setBold(bold)
    return QFontMetrics(font).horizontalAdvance(text)


def cell_min_width() -> int:
    """Width one meter cell needs for its widest value and caption, plus padding.

    The value is measured in the actual LCD font (segmented digits are wider than
    a proportional face), so nothing clips once the 7-segment font is loaded.
    """
    return (
        max(
            _text_width(_WIDEST_VALUE, _VALUE_PT, bold=True, family=seven_segment_family()),
            _text_width(_WIDEST_CAPTION, _CAPTION_PT),
        )
        + 20  # cell margins + frame border
    )


def _cell_value() -> QLabel:
    label = QLabel(_PLACEHOLDER)
    label.setObjectName("meterValue")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setMinimumHeight(28)  # guarantee vertical room for the LCD digits
    return label


def _cell(
    caption: str, value: QLabel, extra: QWidget | None = None, *, colour: str | None = None
) -> QFrame:
    frame = QFrame()
    frame.setObjectName("meterCell")
    if colour is not None:
        # Same tint and edge as the on-stream readout (overlay.telemetry), so a
        # quantity is one colour everywhere: cell, chart line and stream.
        frame.setStyleSheet(
            f"QFrame#meterCell {{ background: {tint(colour, CELL_TINT)}; "
            f"border: 2px solid {shade(colour, 0.15)}; border-radius: 4px; }}"
        )
    frame.setMinimumHeight(68)
    frame.setMinimumWidth(cell_min_width())
    box = QVBoxLayout(frame)
    box.setContentsMargins(8, 4, 8, 4)
    box.setSpacing(2)
    cap = QLabel(caption)
    cap.setObjectName("meterCaption")
    box.addWidget(cap)
    box.addWidget(value, stretch=1)
    if extra is not None:
        box.addWidget(extra)
    return frame
