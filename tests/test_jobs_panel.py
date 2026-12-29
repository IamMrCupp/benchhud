"""Tests for the Jobs panel (in-memory store, offscreen)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from benchhud.jobs.store import JobStatus, JobStore
from benchhud.shell.main_window import MainWindow
from benchhud.shell.panels.jobs import JobsPanel


@pytest.fixture
def store() -> JobStore:
    s = JobStore(":memory:")
    yield s
    s.close()


def test_metadata(qtbot, store) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    assert panel.panel_id == "jobs"
    assert panel.objectName() == "panel__jobs"


def test_lists_existing_jobs_newest_first(qtbot, store) -> None:
    store.create_job("board A")
    store.create_job("board B")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    assert panel.job_list.count() == 2
    assert "board B" in panel.job_list.item(0).text()


def test_create_job_from_device_box(qtbot, store) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.new_device_edit.setText("MacBook A1706")
    panel.create_job()

    assert panel.job_list.count() == 1
    assert panel.new_device_edit.text() == ""  # cleared
    assert panel.selected_job_id() is not None  # newly created job is selected
    assert [j.device for j in store.list_jobs()] == ["MacBook A1706"]


def test_create_ignores_empty_device(qtbot, store) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.new_device_edit.setText("   ")
    panel.create_job()
    assert panel.job_list.count() == 0


def test_selecting_a_job_loads_detail(qtbot, store) -> None:
    job = store.create_job(
        "board", serial="SN1", customer="Acme", symptoms="no power", fault="dead"
    )
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)

    assert panel.device_edit.text() == "board"
    assert panel.serial_edit.text() == "SN1"
    assert panel.customer_edit.text() == "Acme"
    assert panel.symptoms_edit.toPlainText() == "no power"
    assert panel.fault_edit.text() == "dead"
    assert panel.status_combo.currentText() == JobStatus.OPEN


def test_save_writes_detail_back(qtbot, store) -> None:
    job = store.create_job("board")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)

    panel.serial_edit.setText("SN-42")
    panel.symptoms_edit.setPlainText("shorted rail")
    panel.fault_edit.setText("  won't power up ")
    panel.status_combo.setCurrentText(JobStatus.IN_PROGRESS)
    panel.save_current()

    saved = store.get_job(job.id)
    assert saved.serial == "SN-42"
    assert saved.symptoms == "shorted rail"
    assert saved.fault == "won't power up"
    assert saved.status == JobStatus.IN_PROGRESS


def test_a_save_keeps_a_long_fault_line_with_emoji(qtbot, store) -> None:
    """The CLI takes 120 characters; saving another field mustn't shorten them (#648)."""
    fault = "x" * 119 + "\U0001f525"
    job = store.create_job("board", fault=fault)
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)
    panel.serial_edit.setText("SN-42")
    panel.save_current()
    assert store.get_job(job.id).fault == fault


def test_deselecting_clears_the_fault_line(qtbot, store) -> None:
    job = store.create_job("board", fault="dead")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)
    store.delete_job(job.id)
    panel.refresh_jobs()
    assert panel.fault_edit.text() == ""


def test_add_note_appends_to_timeline(qtbot, store) -> None:
    job = store.create_job("board")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)

    panel.note_edit.setText("measured 0.5 ohm")
    panel.add_note()

    assert panel.notes_list.count() == 1
    assert "measured 0.5 ohm" in panel.notes_list.item(0).text()
    assert panel.note_edit.text() == ""
    assert [n.text for n in store.list_notes(job.id)] == ["measured 0.5 ohm"]


def test_add_note_ignored_without_selection_or_text(qtbot, store) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.note_edit.setText("orphan note")
    panel.add_note()  # nothing selected
    assert panel.notes_list.count() == 0

    job = store.create_job("board")
    panel.refresh_jobs()
    panel.select_job(job.id)
    panel.note_edit.setText("   ")
    panel.add_note()  # empty text
    assert store.list_notes(job.id) == []


def test_shell_hosts_jobs_panel(qtbot, store) -> None:
    window = MainWindow(job_store=store)
    qtbot.addWidget(window)
    assert "jobs" in window.panels.panel_ids()


def test_note_timestamp_is_shortened(qtbot, store) -> None:
    from benchhud.shell.panels.jobs import _short_stamp

    assert _short_stamp("2026-07-22T03:37:53+00:00") == "2026-07-22 03:37"


def test_write_report_creates_a_markdown_file(qtbot, store, tmp_path) -> None:
    job = store.create_job("board X", symptoms="no boot")
    store.add_note(job.id, "checked rails")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)

    out = tmp_path / "report.md"
    assert panel.write_report(job.id, str(out)) is True

    text = out.read_text(encoding="utf-8")
    assert "# Repair Report" in text
    assert "board X" in text
    assert "checked rails" in text


def test_write_report_missing_job_returns_false(qtbot, store, tmp_path) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    out = tmp_path / "nope.md"

    assert panel.write_report(999, str(out)) is False
    assert not out.exists()


def test_export_button_present(qtbot, store) -> None:
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    assert panel.export_button.text() == "Export report…"


def test_slug_is_filename_safe() -> None:
    from benchhud.shell.panels.jobs import _slug

    assert _slug("iPhone 12 / logic board") == "iphone-12-logic-board"
    assert _slug("") == "job"


def test_history_hint_hidden_without_prior_jobs(qtbot, store) -> None:
    store.create_job("solo board")
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(1)

    assert panel.history_label.isHidden()
    assert panel.history_label.text() == ""


def test_history_hint_shown_for_repeat_board(qtbot, store) -> None:
    a = store.create_job("iPhone 12")
    store.update_job(a.id, serial="RX9")
    b = store.create_job("iPhone 12")
    store.update_job(b.id, serial="RX9")

    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(b.id)

    assert not panel.history_label.isHidden()
    text = panel.history_label.text()
    assert "Seen before" in text
    assert "serial" in text
    assert f"#{a.id}" in text


def test_history_hint_uses_model_basis_without_serial(qtbot, store) -> None:
    store.create_job("MacBook A1707")
    b = store.create_job("MacBook A1707")

    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(b.id)

    assert "model" in panel.history_label.text()


# --- editing a note (#599) ----------------------------------------------------


def _panel_with_notes(qtbot, store, *texts: str):
    job = store.create_job("board")
    notes = [store.add_note(job.id, text) for text in texts]
    panel = JobsPanel(store)
    qtbot.addWidget(panel)
    panel.select_job(job.id)
    return panel, job, notes


def test_a_note_can_be_edited_and_saved_in_place(qtbot, store) -> None:
    panel, job, (first, _second) = _panel_with_notes(
        qtbot, store, "measured 0.5 oh", "replaced U3300"
    )

    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    assert panel.editing_note_id() == first.id
    assert panel.note_edit.text() == "measured 0.5 oh"  # the bare text, not the time
    assert panel.add_note_button.text() == "Save note"

    panel.note_edit.setText("measured 0.5 ohm on PP3V3")
    panel.add_note()  # Enter and the button both go through here

    assert [n.text for n in store.list_notes(job.id)] == [
        "measured 0.5 ohm on PP3V3",
        "replaced U3300",
    ]
    assert store.list_notes(job.id)[0].created_at == first.created_at
    assert panel.notes_list.count() == 2
    assert "measured 0.5 ohm on PP3V3" in panel.notes_list.item(0).text()
    assert panel.editing_note_id() is None
    assert panel.add_note_button.text() == "Add note"
    assert panel.note_edit.text() == ""
    assert panel.notes_list.currentRow() == 0  # the edited note stays selected


def test_double_clicking_a_note_starts_an_edit(qtbot, store) -> None:
    panel, _job, (_first, second) = _panel_with_notes(qtbot, store, "one", "two")
    panel.notes_list.itemDoubleClicked.emit(panel.notes_list.item(1))
    assert panel.editing_note_id() == second.id
    assert panel.note_edit.text() == "two"


def test_the_edit_button_needs_a_selected_note(qtbot, store) -> None:
    panel, job, _notes = _panel_with_notes(qtbot, store, "one")
    other = store.create_job("other board")
    panel.refresh_jobs()
    panel.select_job(job.id)
    assert not panel.edit_note_button.isEnabled()
    panel.notes_list.setCurrentRow(0)
    assert panel.edit_note_button.isEnabled()
    panel.notes_list.setCurrentRow(-1)
    assert not panel.edit_note_button.isEnabled()
    panel.notes_list.setCurrentRow(0)
    panel.select_job(other.id)  # no notes there
    assert not panel.edit_note_button.isEnabled()


def test_cancel_keeps_the_note_and_brings_back_the_draft(qtbot, store) -> None:
    panel, job, _notes = _panel_with_notes(qtbot, store, "one")
    panel.note_edit.setText("half a new note")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("changed my mind")

    panel.cancel_note_edit()

    assert [n.text for n in store.list_notes(job.id)] == ["one"]
    assert panel.note_edit.text() == "half a new note"
    assert panel.add_note_button.text() == "Add note"


def test_saving_an_edit_brings_back_the_draft(qtbot, store) -> None:
    panel, job, _notes = _panel_with_notes(qtbot, store, "one")
    panel.note_edit.setText("half a new note")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("one, fixed")
    panel.add_note()

    assert [n.text for n in store.list_notes(job.id)] == ["one, fixed"]  # no extra note
    assert panel.note_edit.text() == "half a new note"


def test_escape_in_the_note_field_cancels_an_edit(qtbot, store) -> None:
    panel, job, _notes = _panel_with_notes(qtbot, store, "one")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("typo'd edit")

    qtbot.keyClick(panel.note_edit, Qt.Key.Key_Escape)

    assert panel.editing_note_id() is None
    assert [n.text for n in store.list_notes(job.id)] == ["one"]
    assert panel.note_edit.text() == ""
    assert panel.add_note_button.text() == "Add note"


def test_an_empty_edit_saves_nothing(qtbot, store) -> None:
    panel, job, (note,) = _panel_with_notes(qtbot, store, "one")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("   ")
    panel.add_note()

    assert [n.text for n in store.list_notes(job.id)] == ["one"]
    assert panel.editing_note_id() == note.id  # still editing, nothing lost


def test_picking_another_job_ends_the_edit(qtbot, store) -> None:
    panel, first_job, _notes = _panel_with_notes(qtbot, store, "one")
    other = store.create_job("other board")
    panel.refresh_jobs()
    panel.select_job(first_job.id)
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()

    panel.select_job(other.id)

    assert panel.editing_note_id() is None
    panel.note_edit.setText("for the other board")
    panel.add_note()
    assert [n.text for n in store.list_notes(other.id)] == ["for the other board"]
    assert [n.text for n in store.list_notes(first_job.id)] == ["one"]


def test_saving_the_job_fields_keeps_the_edit_going(qtbot, store) -> None:
    panel, _job, (note,) = _panel_with_notes(qtbot, store, "one")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("one, half fixed")

    panel.serial_edit.setText("SN-42")
    panel.save_current()  # reloads the list and the same job

    assert panel.editing_note_id() == note.id
    assert panel.note_edit.text() == "one, half fixed"


def test_a_second_edit_waits_for_the_first(qtbot, store) -> None:
    """Starting another edit mid-edit would drop the text being typed."""
    panel, _job, (first, _second) = _panel_with_notes(qtbot, store, "one", "two")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("one, half fixed")
    assert not panel.edit_note_button.isEnabled()

    panel.notes_list.setCurrentRow(1)
    assert not panel.edit_note_button.isEnabled()
    panel.notes_list.itemDoubleClicked.emit(panel.notes_list.item(1))
    panel.edit_selected_note()

    assert panel.editing_note_id() == first.id
    assert panel.note_edit.text() == "one, half fixed"
    panel.cancel_note_edit()
    assert panel.edit_note_button.isEnabled()  # row 1 is still selected


def test_a_note_added_elsewhere_mid_edit_doesnt_move_the_edit(qtbot, store) -> None:
    """The flash, minipro and capture paths add a note and refresh the list."""
    panel, job, (first,) = _panel_with_notes(qtbot, store, "one")
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("one, fixed")

    store.add_note(job.id, "flashed W25Q64: verify OK")
    panel.refresh_notes()
    panel.add_note()

    assert [n.text for n in store.list_notes(job.id)] == [
        "one, fixed",
        "flashed W25Q64: verify OK",
    ]
    assert first.id == store.list_notes(job.id)[0].id


def test_job_set_from_the_cli_keeps_the_edit_going(qtbot, store) -> None:
    """`benchhud job set` on this job or another, with or without a list reload."""
    panel, job, (note,) = _panel_with_notes(qtbot, store, "one")
    elsewhere = store.create_job("other board")  # not in the panel's list yet
    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    panel.note_edit.setText("one, half fixed")

    panel.update_job_fields(job.id, serial="SN-1")
    panel.update_job_fields(elsewhere.id, serial="SN-2")

    assert panel.selected_job_id() == job.id
    assert panel.editing_note_id() == note.id
    assert panel.note_edit.text() == "one, half fixed"


def _field_keeps_escape(panel) -> bool:
    """Whether the note field takes Escape ahead of any shortcut.

    Qt sends the focused widget a ShortcutOverride first and only fires a
    shortcut when that comes back ignored. The offscreen platform never makes
    a window active, so the window's own shortcut can't be driven here.
    """
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    event = QKeyEvent(
        QEvent.Type.ShortcutOverride, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
    )
    event.ignore()
    QApplication.sendEvent(panel.note_edit, event)
    return event.isAccepted()


def test_escape_while_editing_a_note_stays_in_the_panel(qtbot, store) -> None:
    """The window's Escape (cancel calibration) doesn't fire mid-edit, and still
    can otherwise: a second Escape shortcut would make both ambiguous."""
    panel, _job, _notes = _panel_with_notes(qtbot, store, "one")
    assert not _field_keeps_escape(panel)

    panel.notes_list.setCurrentRow(0)
    panel.edit_selected_note()
    assert _field_keeps_escape(panel)

    panel.cancel_note_edit()
    assert not _field_keeps_escape(panel)


def test_the_window_has_one_escape_shortcut(qtbot, store) -> None:
    """The panel leaves Escape to the window's one shortcut (see above)."""
    from PySide6.QtGui import QKeySequence, QShortcut

    window = MainWindow(job_store=store)
    qtbot.addWidget(window)
    escapes = [
        s for s in window.findChildren(QShortcut) if s.key() == QKeySequence(Qt.Key.Key_Escape)
    ]
    assert len(escapes) == 1
