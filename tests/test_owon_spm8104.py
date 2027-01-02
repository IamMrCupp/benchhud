"""Tests for the OWON SPM8104 driver (hardware-free, via FakeSerialPort)."""

from __future__ import annotations

import pytest

from benchhud.instruments.owon_spm8104 import (
    DEFAULT_LIMITS,
    DMM_SETTLE_POLLS,
    ControlDisabledError,
    DmmReading,
    InstrumentLimitError,
    InstrumentLimits,
    SetpointNotAppliedError,
    from_serial_port,
    parse_dmm_config,
    parse_reading,
)


def test_identify(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial)
    assert owon.identify() == "OWON,SPM8104,25390427,FV:V1.0.0"


def test_read_dmm_continuity_status(fake_owon_serial) -> None:
    # Verified bench response: "CONT,OL,Manual,"
    owon = from_serial_port(fake_owon_serial)
    reading = owon.read_dmm()
    assert reading.mode == "CONT"
    assert reading.value is None
    assert reading.status == "OL"
    assert reading.ranging == "Manual"


def test_read_dmm_numeric_mode(make_fake_serial) -> None:
    port = make_fake_serial({"CONFigure:ALL?": "VDC,3.301,Auto,"})
    reading = from_serial_port(port).read_dmm()
    assert reading.mode == "VDC"
    assert reading.value == 3.301
    assert reading.status is None
    assert reading.ranging == "Auto"


def test_measure_voltage_and_current(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial)
    assert owon.measure_voltage() == 3.300
    assert owon.measure_current() == 0.150


def test_measure_writes_expected_commands(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial)
    owon.measure_voltage()
    owon.measure_current()
    assert fake_owon_serial.written == ["MEAS:VOLT?", "MEAS:CURR?"]


def test_close_propagates(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial)
    owon.close()
    assert fake_owon_serial.closed is True


def test_parse_dmm_config_handles_short_and_empty() -> None:
    empty = parse_dmm_config("")
    assert isinstance(empty, DmmReading)
    assert empty.mode == ""
    assert empty.value is None

    partial = parse_dmm_config("VDC,1.5")
    assert partial.mode == "VDC"
    assert partial.value == 1.5
    assert partial.ranging == ""


def test_a_reading_with_its_unit_attached_is_a_number() -> None:
    """The SPM8104 sends the unit with the number (#653): open leads in VOLT:DC."""
    reading = parse_dmm_config("VOLT:DC,-0.0003V,Auto,")
    assert reading.mode == "VOLT:DC"
    assert reading.value == pytest.approx(-0.0003)
    assert reading.unit == "V"
    assert reading.status is None
    assert reading.ranging == "Auto"


@pytest.mark.parametrize(
    ("text", "value", "unit"),
    [
        ("3.301", 3.301, ""),
        ("-0.0003V", -0.0003, "V"),
        ("12.3mV", 0.0123, "V"),
        ("12.3 mV", 0.0123, "V"),
        ("0.412V", 0.412, "V"),
        ("4.7kΩ", 4700.0, "Ω"),
        ("4.7K\u2126", 4700.0, "Ω"),
        ("1.2MOHM", 1.2e6, "Ω"),
        ("220ohm", 220.0, "Ω"),
        ("150mA", 0.15, "A"),
        ("10uF", 1e-5, "F"),
        ("47nF", 4.7e-8, "F"),
        ("50.00Hz", 50.0, "Hz"),
        ("1.5kHz", 1500.0, "Hz"),
        ("+1.0E-3V", 0.001, "V"),
        ("25.4°C", 25.4, "°C"),
    ],
)
def test_readings_scale_to_base_units(text, value, unit) -> None:
    assert parse_reading(text) == (pytest.approx(value), unit)


@pytest.mark.parametrize("text", ["OL", "-OL", "", "----", "1.5k", "V", "3.3VV", "nan", "inf"])
def test_anything_but_a_number_stays_a_status(text) -> None:
    assert parse_reading(text) is None
    reading = parse_dmm_config(f"RES,{text},Manual,")
    assert reading.value is None
    assert reading.unit == ""
    assert reading.status == (text or None)


# What the bench's SPM8104 really sent, leads open (#653, captured 2027-01-02
# off its serial port). Four fields; the last is the range.
_BENCH_SETTLED = [
    ("VOLT:DC,-0.0003V,AUTO,2V", -0.0003, None, "V"),
    ("VOLT:AC,+0.4183V,AUTO,2V", 0.4183, None, "V"),
    ("CURR:DC,+00.000A,Manual,10A", 0.0, None, "A"),
    ("CURR:AC,+00.000A,Manual,10A", 0.0, None, "A"),
    ("RES,OL,AUTO,100M Ohm", None, "OL", ""),
    ("CONT,OL,Manual,", None, "OL", ""),
    ("DIOD,Open,Manual,", None, "Open", ""),
    ("CAP,+00.000nF,AUTO,20nF", 0.0, None, "F"),
]


@pytest.mark.parametrize(("reply", "value", "status", "unit"), _BENCH_SETTLED)
def test_the_bench_meters_own_replies(reply, value, status, unit) -> None:
    reading = parse_dmm_config(reply + "\n")
    assert reading.value == (pytest.approx(value) if value is not None else None)
    assert reading.status == status
    assert reading.unit == unit


def test_a_reading_in_the_wrong_unit_for_its_mode_is_no_reading() -> None:
    """Just after a switch to RES the meter sent 0 amps for a poll (#653)."""
    reading = parse_dmm_config("RES,+0.0000A,Manual,2k Ohm")
    assert reading.value is None
    assert reading.status is None


@pytest.mark.parametrize(("text", "value"), [("+1.234kOhm", 1234.0), ("1.234 k Ohm", 1234.0)])
def test_resistance_with_a_prefix_however_its_spaced(text, value) -> None:
    # Not yet seen with a number on the bench; the range field says "2k Ohm".
    assert parse_reading(text) == (pytest.approx(value), "Ω")


def test_the_polls_just_after_a_mode_change_are_not_readings(make_fake_serial) -> None:
    """After a switch the meter sends placeholders for a poll or two (#653):
    CONT's +000.00Ohm would read as a dead short."""
    port = make_fake_serial({"CONFigure:ALL?": "VOLT:DC,-0.0003V,AUTO,2V"})
    owon = from_serial_port(port)
    assert owon.read_dmm().value == pytest.approx(-0.0003)  # the first reading counts

    port._responses["CONFigure:ALL?"] = "CONT,+000.00Ohm,Manual,"
    for _ in range(DMM_SETTLE_POLLS):
        settling = owon.read_dmm()
        assert settling.mode == "CONT"
        assert (settling.value, settling.status) == (None, None)

    port._responses["CONFigure:ALL?"] = "CONT,OL,Manual,"
    assert owon.read_dmm().status == "OL"
    port._responses["CONFigure:ALL?"] = "CONT,+000.42Ohm,Manual,"
    assert owon.read_dmm().value == pytest.approx(0.42)  # the same mode: no settling


# --- control commands (#164) ---------------------------------------------
#
# The commands themselves are UNVERIFIED against real hardware — these tests
# pin the *driver's* behavior (what goes on the wire, what never does), which
# is what a bench session will later correct in one place.


def test_set_voltage_writes_command(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.set_voltage(3.3)
    assert fake_owon_serial.written == ["VOLT 3.300"]


def test_set_current_limit_writes_command(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.set_current_limit(0.5)
    assert fake_owon_serial.written == ["CURR 0.500"]


def test_output_on_off_write_commands(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.output_on()
    owon.output_off()
    assert fake_owon_serial.written == ["OUTP ON", "OUTP OFF"]


def test_set_dmm_mode_sends_the_function_form(fake_owon_serial) -> None:
    """CONFigure:<mode> was ignored; FUNCtion:<mode> switches it (#283)."""
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.set_dmm_mode("VOLT:DC")
    owon.set_dmm_mode("diod")
    assert fake_owon_serial.written == ["FUNCtion:VOLTage:DC", "FUNCtion:DIODe"]


@pytest.mark.parametrize("mode", ["FREQ", "", "VOLT:DC\nOUTP ON"])
def test_only_the_meters_modes_reach_the_wire(fake_owon_serial, mode) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    with pytest.raises(ValueError, match="unknown DMM mode"):
        owon.set_dmm_mode(mode)
    assert fake_owon_serial.written == []


def test_voltage_above_ceiling_never_reaches_the_wire(fake_owon_serial) -> None:
    """The point of the ceiling: refused setpoints are not sent, not clamped."""
    owon = from_serial_port(fake_owon_serial, InstrumentLimits(5.5, 1.0), control_enabled=True)
    with pytest.raises(InstrumentLimitError, match="exceeds the configured"):
        owon.set_voltage(12.0)
    assert fake_owon_serial.written == []


def test_current_above_ceiling_never_reaches_the_wire(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, InstrumentLimits(5.5, 1.0), control_enabled=True)
    with pytest.raises(InstrumentLimitError, match="exceeds the configured"):
        owon.set_current_limit(3.0)
    assert fake_owon_serial.written == []


def test_negative_setpoint_refused(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    with pytest.raises(InstrumentLimitError, match="negative"):
        owon.set_voltage(-1.0)
    assert fake_owon_serial.written == []


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_setpoint_refused(fake_owon_serial, value) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    with pytest.raises(InstrumentLimitError, match="not a finite"):
        owon.set_voltage(value)
    assert fake_owon_serial.written == []


def test_raised_ceiling_allows_a_higher_setpoint(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, InstrumentLimits(30.0, 5.0), control_enabled=True)
    owon.set_voltage(12.0)
    assert fake_owon_serial.written == ["VOLT 12.000"]


def test_setpoint_exactly_at_ceiling_is_allowed(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, InstrumentLimits(5.5, 1.0), control_enabled=True)
    owon.set_voltage(5.5)
    assert fake_owon_serial.written == ["VOLT 5.500"]


def test_default_limits_are_conservative() -> None:
    """A driver built without limits must not be an unlimited one."""
    assert DEFAULT_LIMITS.max_voltage == 5.5
    assert DEFAULT_LIMITS.max_current == 1.0


def test_limits_are_readable(fake_owon_serial) -> None:
    limits = InstrumentLimits(max_voltage=20.0, max_current=2.0)
    assert from_serial_port(fake_owon_serial, limits).limits == limits


# --- the control gate ----------------------------------------------------


def test_control_is_off_by_default(fake_owon_serial) -> None:
    """Read-only telemetry is the posture you get unless you ask for more."""
    assert from_serial_port(fake_owon_serial).control_enabled is False


@pytest.mark.parametrize(
    "action",
    [
        lambda d: d.set_voltage(3.3),
        lambda d: d.set_current_limit(0.5),
        lambda d: d.output_on(),
        lambda d: d.set_dmm_mode("VOLT:DC"),
    ],
    ids=["set_voltage", "set_current_limit", "output_on", "set_dmm_mode"],
)
def test_state_changing_commands_refused_when_control_is_off(fake_owon_serial, action) -> None:
    owon = from_serial_port(fake_owon_serial)
    with pytest.raises(ControlDisabledError, match="instrument control is off"):
        action(owon)
    assert fake_owon_serial.written == []


def test_output_off_works_with_control_disabled(fake_owon_serial) -> None:
    """The gate stops the HUD energizing a rail, never de-energizing one."""
    owon = from_serial_port(fake_owon_serial)
    owon.output_off()
    assert fake_owon_serial.written == ["OUTP OFF"]


def test_reads_are_unaffected_by_the_control_gate(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial)
    assert owon.measure_voltage() == 3.300
    assert owon.read_dmm().mode == "CONT"


# --- verified writes (#289) ------------------------------------------------


def test_applied_setpoints_are_read_back(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.apply_voltage(3.3)
    owon.apply_current_limit(0.25)
    owon.apply_output(True)
    owon.apply_output(False)
    assert fake_owon_serial.written == [
        "VOLT 3.300", "VOLT?", "CURR 0.250", "CURR?", "OUTP ON", "OUTP?", "OUTP OFF", "OUTP?",
    ]  # fmt: skip


def test_a_dropped_setpoint_is_reported_not_trusted(fake_owon_serial) -> None:
    """The OWON ignored writes without an error (#280): say so, with both values."""
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.apply_current_limit(0.8)
    fake_owon_serial.drop.add("CURR")
    with pytest.raises(SetpointNotAppliedError, match=r"asked for 0\.250 A.*is 0\.800 A"):
        owon.apply_current_limit(0.25)


def test_an_output_that_stays_on_is_reported(fake_owon_serial) -> None:
    owon = from_serial_port(fake_owon_serial, control_enabled=True)
    owon.apply_output(True)
    fake_owon_serial.drop.add("OUTP")
    with pytest.raises(SetpointNotAppliedError, match="output OFF, the supply reports ON"):
        owon.apply_output(False)


def test_an_unreadable_read_back_is_a_failure(make_fake_serial) -> None:
    owon = from_serial_port(make_fake_serial({}), control_enabled=True)
    with pytest.raises(SetpointNotAppliedError, match="reads nothing"):
        owon.apply_voltage(5.0)


def test_output_state_is_read_without_control(fake_owon_serial) -> None:
    """Asked before an update replaces benchhud (#626): a read, so no control gate."""
    assert from_serial_port(fake_owon_serial, control_enabled=True).output_is_on() is False
    on = from_serial_port(fake_owon_serial, control_enabled=True)
    on.apply_output(True)
    assert from_serial_port(fake_owon_serial, control_enabled=False).output_is_on() is True


def test_an_odd_output_answer_is_not_read_as_off(make_fake_serial) -> None:
    owon = from_serial_port(make_fake_serial({"OUTP?": "1"}))
    with pytest.raises(ValueError, match="answered 1"):
        owon.output_is_on()
    with pytest.raises(ValueError, match="answered nothing"):
        from_serial_port(make_fake_serial({})).output_is_on()
