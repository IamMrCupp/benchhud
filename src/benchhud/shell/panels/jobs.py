"""Jobs panel — track board-repair jobs on the bench.

A list of jobs (newest first), the selected job's details, and its note
timeline. Backed by :class:`~benchhud.jobs.store.JobStore`; the store is injected
so tests run against an in-memory database.

This is the surface a later "capture to job" action hooks into — appending the
current scope/thermal frame and live meter readings as timeline entries.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from benchhud.boards.library import BoardFile, BoardLibrary
from benchhud.browser_sources.control import FIELD_LIMITS
from benchhud.jobs.capture import CaptureContext, capture_to_job
from benchhud.jobs.report import export_report
from benchhud.jobs.store import Job, JobStatus, JobStore
from benchhud.shell.panel import PANEL_MARGINS, Panel
from benchhud.shell.qt_util import fit_combo_popup, grow_fields
from benchhud.shell.ticket_picker import TicketPickerDialog
from benchhud.tickets.importer import import_ticket
from benchhud.tickets.source import Ticket, TicketSource

log = logging.getLogger(__name__)

CaptureProvider = Callable[[], CaptureContext | None]
TicketSourceProvider = Callable[[], TicketSource]
BoardLibraryProvider = Callable[[], BoardLibrary]
OpenBoardFn = Callable[[Path], bool]


def preferred_board_file(files: list[BoardFile]) -> BoardFile | None:
    """Pick which format to hand OpenBoardView — its native .obv first."""
    for fmt in ("obv", "brd", "bdv"):
        for board in files:
            if board.format == fmt:
                return board
    return files[0] if files else None


def _short_stamp(iso: str) -> str:
    """``2026-07-22T03:37:53+00:00`` → ``2026-07-22 03:37`` (keeps notes narrow)."""
    return iso[:16].replace("T", " ")


_ADD_PLACEHOLDER = "Add a note…"
_EDIT_PLACEHOLDER = "Edit the note — Enter saves, Esc cancels"

#: Where a note row keeps its bare text, without the time in front.
_NOTE_TEXT_ROLE = Qt.ItemDataRole.UserRole + 1


def _is_escape(event: QEvent) -> bool:
    return isinstance(event, QKeyEvent) and event.key() == Qt.Key.Key_Escape


def _row_text(job: Job) -> str:
    """A job's line in the list: ``#12  MacBook Pro — open``."""
    return f"#{job.id}  {job.device} — {job.status}"


def _slug(text: str) -> str:
    """A filename-safe slug for the export default name (dashes collapsed)."""
    out: list[str] = []
    for char in text.lower():
        if char.isalnum():
            out.append(char)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-") or "job"


class JobsPanel(Panel):
    panel_id = "jobs"
    panel_title = "Jobs"

    #: The selected job changed, or its fields were saved. Carries nothing:
    #: listeners read what they need (the browser-source job card, #180).
    job_changed = Signal()

    def __init__(
        self,
        store: JobStore,
        capture_provider: CaptureProvider | None = None,
        ticket_source: TicketSourceProvider | None = None,
        board_library: BoardLibraryProvider | None = None,
        open_board: OpenBoardFn | None = None,
        open_schematic: OpenBoardFn | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._capture_provider = capture_provider
        self._ticket_source = ticket_source
        self._board_library = board_library
        self._open_board = open_board
        self._open_schematic = open_schematic
        self._board_files: list[BoardFile] = []
        self._schematic_files: list[BoardFile] = []
        # The note being edited (#599), and what was in the field before.
        self._editing_note: int | None = None
        self._editing_job: int | None = None
        self._note_draft = ""
        # What the store already has, so restoring it at start isn't a write.
        try:
            self._remembered_job: int | None = store.selected_job_id()
        except sqlite3.Error:
            self._remembered_job = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PANEL_MARGINS)
        layout.addLayout(self._build_new_row())
        layout.addWidget(self.job_list_widget())
        layout.addWidget(self._build_detail())
        self.history_label = QLabel()
        self.history_label.setObjectName("JobHistoryHint")
        self.history_label.setWordWrap(True)
        self.history_label.setVisible(False)
        layout.addWidget(self.history_label)
        layout.addWidget(self._build_board_row())
        layout.addWidget(QLabel("Notes"))
        layout.addWidget(self._build_notes())

        self.refresh_jobs()

    # --- construction ----------------------------------------------------

    def _build_new_row(self) -> QHBoxLayout:
        self.new_device_edit = QLineEdit()
        self.new_device_edit.setPlaceholderText("Device / board…")
        self.new_device_edit.returnPressed.connect(self.create_job)
        self.new_device_edit.setMinimumWidth(60)
        self.new_button = QPushButton("New job")
        self.new_button.clicked.connect(self.create_job)
        self.import_button = QPushButton("Import…")
        self.import_button.setToolTip("Import an open ticket from intake onto the bench")
        self.import_button.clicked.connect(self.import_from_ticket)
        # Only useful when a ticket source is wired in.
        self.import_button.setVisible(self._ticket_source is not None)

        row = QHBoxLayout()
        row.addWidget(self.new_device_edit, stretch=1)
        row.addWidget(self.new_button)
        row.addWidget(self.import_button)
        return row

    def job_list_widget(self) -> QListWidget:
        self.job_list = QListWidget()
        self.job_list.setMinimumHeight(90)
        self.job_list.currentItemChanged.connect(lambda *_: self._selection_changed())
        return self.job_list

    def _build_detail(self) -> QWidget:
        self.device_edit = QLineEdit()
        self.serial_edit = QLineEdit()
        self.customer_edit = QLineEdit()
        self.symptoms_edit = QPlainTextEdit()
        self.symptoms_edit.setMaximumHeight(60)
        # Goes on air, so the label and the tooltip both say so (#648).
        self.fault_edit = QLineEdit()
        self.fault_edit.setMaxLength(FIELD_LIMITS["fault"])
        self.fault_edit.setPlaceholderText("What's wrong, in a few words")
        self.fault_edit.setToolTip(
            "Shown on the stream's job card. Leave out names and anything private."
        )
        self.status_combo = QComboBox()
        self.status_combo.addItems([s.value for s in JobStatus])
        self.status_combo.setMinimumContentsLength(8)
        fit_combo_popup(self.status_combo)
        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self.save_current)
        self.export_button = QPushButton("Export report…")
        self.export_button.setToolTip("Save a customer-facing repair report (Markdown)")
        self.export_button.clicked.connect(self.export_report)

        buttons = QHBoxLayout()
        buttons.addWidget(self.save_button)
        buttons.addStretch(1)
        buttons.addWidget(self.export_button)

        form = QFormLayout()
        grow_fields(form)
        form.addRow("Device", self.device_edit)
        form.addRow("Serial", self.serial_edit)
        form.addRow("Customer", self.customer_edit)
        form.addRow("Symptoms", self.symptoms_edit)
        form.addRow("On stream", self.fault_edit)
        form.addRow("Status", self.status_combo)
        # The buttons span the panel: under the field column they set the
        # panel's minimum width past a narrow dock's (#230).
        widget = QWidget()
        box = QVBoxLayout(widget)
        box.setContentsMargins(0, 0, 0, 0)
        box.addLayout(form)
        box.addLayout(buttons)
        return widget

    def _build_notes(self) -> QWidget:
        self.notes_list = QListWidget()
        self.notes_list.setMinimumHeight(80)
        self.notes_list.itemDoubleClicked.connect(self._edit_note_item)
        self.notes_list.currentItemChanged.connect(lambda *_: self._update_edit_button())
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText(_ADD_PLACEHOLDER)
        self.note_edit.returnPressed.connect(self.add_note)
        self.note_edit.setMinimumWidth(60)
        # Escape leaves an edit. The window's own Escape (cancel calibration)
        # still gets the key whenever no note is being edited.
        self.note_edit.installEventFilter(self)
        self.add_note_button = QPushButton("Add note")
        self.add_note_button.clicked.connect(self.add_note)
        self.edit_note_button = QPushButton("Edit note")
        self.edit_note_button.setToolTip("Change the selected note's text (or double-click it)")
        self.edit_note_button.clicked.connect(self.edit_selected_note)
        self.edit_note_button.setEnabled(False)
        self.capture_button = QPushButton("Capture bench")
        self.capture_button.setToolTip(
            "Attach the current scope + thermal frames and live meter readings"
        )
        self.capture_button.clicked.connect(self.capture_bench)

        row = QHBoxLayout()
        row.addWidget(self.note_edit, stretch=1)
        row.addWidget(self.add_note_button)
        # Its own row: beside the note field it made the panel wider than the dock.
        capture_row = QHBoxLayout()
        capture_row.addWidget(self.edit_note_button)
        capture_row.addStretch(1)
        capture_row.addWidget(self.capture_button)

        widget = QWidget()
        box = QVBoxLayout(widget)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.notes_list)
        box.addLayout(row)
        box.addLayout(capture_row)
        return widget

    def _build_board_row(self) -> QWidget:
        self.board_label = QLabel()
        self.board_label.setObjectName("JobBoardHint")
        self.board_label.setWordWrap(True)
        self.open_board_button = QPushButton("Open board")
        self.open_board_button.setToolTip("Open this board in the configured viewer")
        self.open_board_button.clicked.connect(self.open_board_for_selected)
        self.open_schematic_button = QPushButton("Open schematic")
        self.open_schematic_button.setToolTip("Open this board's schematic PDF")
        self.open_schematic_button.clicked.connect(self.open_schematic_for_selected)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.open_board_button)
        buttons.addWidget(self.open_schematic_button)
        row = QVBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.board_label)
        row.addLayout(buttons)
        widget = QWidget()
        widget.setLayout(row)
        self._board_row = widget
        widget.setVisible(False)
        return widget

    # --- actions ---------------------------------------------------------

    def create_job(self) -> None:
        """Create a job from the device box (ignored when empty)."""
        if self.create_job_named(self.new_device_edit.text()) is not None:
            self.new_device_edit.clear()

    def create_job_named(self, device: str, **fields: str) -> Job | None:
        """Create a job for ``device`` and select it; None when the name is empty.

        What **New job** does, without the device box: ``benchhud job new``
        lands here (#433) and leaves whatever is being typed in the box alone.
        ``fields`` are the other columns to fill in at the same time (#436).
        """
        device = device.strip()
        if not device:
            return None
        job = self._store.create_job(device, **fields)
        self.refresh_jobs()
        self.select_job(job.id)
        return job

    def update_job_fields(self, job_id: int, **fields: str) -> Job | None:
        """Save ``fields`` on a job, as **Save** does; None when there's no such job.

        ``benchhud job set`` lands here (#436). The selection stays where it
        is. When the job is the one open in the detail form, the form is
        reloaded, so a later **Save** can't write the old values back; an edit
        to any other job leaves the form, and whatever's half-typed in it, alone.
        """
        if self._store.get_job(job_id) is None:
            return None
        job = self._store.update_job(job_id, **fields)
        assert job is not None  # it existed a moment ago, on this thread
        item = self._item_for(job_id)
        if item is None:
            # The list predates this job: reload it, and keep the selection.
            selected = self.selected_job_id()
            self.refresh_jobs()
            if selected is not None:
                self.select_job(selected)
            return job
        item.setText(_row_text(job))
        if self.selected_job_id() == job_id:
            self._load_selected()
        return job

    def import_from_ticket(self) -> TicketPickerDialog | None:
        """Open the intake queue, let the operator pick a ticket, import it."""
        if self._ticket_source is None:
            return None
        tickets = self._ticket_source().list_open_tickets()
        dialog = TicketPickerDialog(tickets, parent=self)
        dialog.accepted.connect(lambda: self._import_selected(dialog))
        dialog.open()
        return dialog

    def _import_selected(self, dialog: TicketPickerDialog) -> None:
        ticket = dialog.selected_ticket()
        if ticket is not None:
            self.import_ticket_onto_bench(ticket)

    def import_ticket_onto_bench(self, ticket: Ticket) -> Job:
        """Create (or reselect) the local job for ``ticket`` and focus it.

        Idempotent via :func:`import_ticket` — re-importing the same ticket
        reselects the existing job rather than duplicating it.
        """
        job = import_ticket(self._store, ticket)
        self.refresh_jobs()
        self.select_job(job.id)
        return job

    def save_current(self) -> None:
        """Write the detail fields back to the selected job."""
        job_id = self.selected_job_id()
        if job_id is None:
            return
        self._store.update_job(
            job_id,
            device=self.device_edit.text().strip(),
            serial=self.serial_edit.text().strip(),
            customer=self.customer_edit.text().strip(),
            symptoms=self.symptoms_edit.toPlainText().strip(),
            fault=self.fault_edit.text().strip(),
            status=self.status_combo.currentText(),
        )
        self.refresh_jobs()
        self.select_job(job_id)

    def add_note(self) -> None:
        """Append a note to the selected job (ignored when empty/none selected).

        While a note is being edited, this saves that note instead (#599).
        """
        if self._editing_note is not None:
            self.save_note_edit()
            return
        job_id = self.selected_job_id()
        text = self.note_edit.text().strip()
        if job_id is None or not text:
            return
        self._store.add_note(job_id, text)
        self.note_edit.clear()
        self.refresh_notes()

    # --- editing a note (#599) ---------------------------------------------

    def edit_selected_note(self) -> None:
        """Put the selected note's text in the note field to change it."""
        item = self.notes_list.currentItem()
        if item is not None:
            self._edit_note_item(item)

    def _edit_note_item(self, item: QListWidgetItem) -> None:
        note_id = item.data(Qt.ItemDataRole.UserRole)
        # One edit at a time: starting another would drop what's typed in this one.
        if note_id is None or self._editing_note is not None:
            return
        # A note typed but not added yet comes back after the edit.
        self._note_draft = self.note_edit.text()
        self._editing_note = int(note_id)
        self._editing_job = self.selected_job_id()
        self.note_edit.setText(item.data(_NOTE_TEXT_ROLE))
        self.note_edit.setPlaceholderText(_EDIT_PLACEHOLDER)
        self.add_note_button.setText("Save note")
        self._update_edit_button()
        self.note_edit.setFocus()
        self.note_edit.selectAll()

    def editing_note_id(self) -> int | None:
        return self._editing_note

    def save_note_edit(self) -> None:
        """Write the edited text over the note. An empty field saves nothing."""
        note_id = self._editing_note
        text = self.note_edit.text().strip()
        if note_id is None or not text:
            return
        self._store.update_note(note_id, text)
        self.cancel_note_edit()
        self.refresh_notes()
        self._select_note(note_id)

    def cancel_note_edit(self) -> None:
        """Back to adding notes, with whatever was typed before the edit."""
        if self._editing_note is None:
            return
        self._editing_note = None
        self._editing_job = None
        self.note_edit.setText(self._note_draft)
        self._note_draft = ""
        self.note_edit.setPlaceholderText(_ADD_PLACEHOLDER)
        self.add_note_button.setText("Add note")
        self._update_edit_button()

    def _select_note(self, note_id: int) -> None:
        for row in range(self.notes_list.count()):
            item = self.notes_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == note_id:
                self.notes_list.setCurrentItem(item)
                return

    def _update_edit_button(self) -> None:
        self.edit_note_button.setEnabled(
            self._editing_note is None and self.notes_list.currentItem() is not None
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Escape in the note field ends an edit, ahead of the window's Escape."""
        if watched is self.note_edit and self._editing_note is not None:
            if event.type() == QEvent.Type.ShortcutOverride and _is_escape(event):
                event.accept()  # the field takes the key, not the shortcut
                return True
            if event.type() == QEvent.Type.KeyPress and _is_escape(event):
                self.cancel_note_edit()
                return True
        return super().eventFilter(watched, event)

    def capture_bench(self) -> None:
        """Attach the current scope/thermal frames + meter readings to the job."""
        job_id = self.selected_job_id()
        if job_id is None or self._capture_provider is None:
            return
        context = self._capture_provider()
        if context is None:
            return
        capture_to_job(self._store, job_id, context)
        self.refresh_notes()

    def export_report(self) -> None:
        """Prompt for a path and write the selected job's repair report."""
        job_id = self.selected_job_id()
        if job_id is None:
            return
        job = self._store.get_job(job_id)
        suggested = f"repair-report-{_slug(job.device) if job else job_id}.md"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export repair report", suggested, "Markdown (*.md)"
        )
        if path:
            self.write_report(job_id, path)

    def write_report(self, job_id: int, path: str) -> bool:
        """Render the job's report to ``path``. Returns False if it doesn't exist."""
        markdown = export_report(
            self._store, job_id, generated_at=datetime.now(UTC).isoformat(timespec="seconds")
        )
        if markdown is None:
            return False
        Path(path).write_text(markdown, encoding="utf-8")
        return True

    # --- state -----------------------------------------------------------

    def refresh_jobs(self) -> None:
        self.job_list.blockSignals(True)
        self.job_list.clear()
        for job in self._store.list_jobs():
            item = QListWidgetItem(_row_text(job))
            item.setData(Qt.ItemDataRole.UserRole, job.id)
            self.job_list.addItem(item)
        self.job_list.blockSignals(False)
        self._load_selected()

    def refresh_notes(self) -> None:
        self.notes_list.clear()
        job_id = self.selected_job_id()
        if job_id is None:
            return
        for note in self._store.list_notes(job_id):
            item = QListWidgetItem(f"{_short_stamp(note.created_at)}  {note.text}")
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            item.setData(_NOTE_TEXT_ROLE, note.text)
            self.notes_list.addItem(item)

    def _selection_changed(self) -> None:
        """A row was picked, by a click, the CLI or a restore."""
        self._load_selected()
        self._remember_selection()

    def _remember_selection(self) -> None:
        """Save which job is selected, so a restart can put it back (#497).

        Only from a real change of row. ``refresh_jobs`` empties the list and
        refills it with the signals off, so a reload never forgets the job on
        its way through.
        """
        job_id = self.selected_job_id()
        if job_id == self._remembered_job:
            return
        try:
            self._store.set_selected_job(job_id)
        except sqlite3.Error:
            # Selecting still works; it just won't survive the next restart.
            log.warning("could not remember the selected job", exc_info=True)
            return
        self._remembered_job = job_id

    def restore_selection(self) -> bool:
        """Select the job that was selected when benchhud last ran (#497).

        Only when it's still there and not finished; see
        :meth:`JobStore.restorable_job`. Returns whether a job was selected.
        The window calls this once everything that listens for ``job_changed``
        is connected, so the job card, the readings and the board reference
        all follow.
        """
        try:
            job = self._store.restorable_job()
        except sqlite3.Error:
            log.warning("could not read the remembered job", exc_info=True)
            return False
        if job is None:
            return False
        self.select_job(job.id)
        return self.selected_job_id() == job.id

    def selected_job_id(self) -> int | None:
        item = self.job_list.currentItem()
        return None if item is None else int(item.data(Qt.ItemDataRole.UserRole))

    def select_job(self, job_id: int) -> None:
        item = self._item_for(job_id)
        if item is not None:
            self.job_list.setCurrentItem(item)

    def _item_for(self, job_id: int) -> QListWidgetItem | None:
        for row in range(self.job_list.count()):
            item = self.job_list.item(row)
            if int(item.data(Qt.ItemDataRole.UserRole)) == job_id:
                return item
        return None

    def _load_selected(self) -> None:
        job_id = self.selected_job_id()
        # An edit belongs to the job it started on. A reload of the same job
        # (its fields saved, a `benchhud job` command) leaves it going. So does
        # the empty moment in the middle of a reload, before the job is
        # selected again.
        if job_id is not None and job_id != self._editing_job:
            self.cancel_note_edit()
        job = self._store.get_job(job_id) if job_id is not None else None
        if job is None:
            for edit in (self.device_edit, self.serial_edit, self.customer_edit, self.fault_edit):
                edit.clear()
            self.symptoms_edit.clear()
            self.notes_list.clear()
            self._update_history(None)
            self._update_board(None)
            self.job_changed.emit()
            return
        self.device_edit.setText(job.device)
        self.serial_edit.setText(job.serial)
        self.customer_edit.setText(job.customer)
        self.symptoms_edit.setPlainText(job.symptoms)
        self.fault_edit.setText(job.fault)
        self.status_combo.setCurrentText(job.status)
        self.refresh_notes()
        self._update_history(job)
        self._update_board(job)
        self.job_changed.emit()

    def _update_board(self, job: Job | None) -> None:
        """Show the job's board, its formats, and whether a schematic is filed."""
        board_id = (job.board_id or "").strip() if job is not None else ""
        if not board_id:
            self._board_files = []
            self._schematic_files = []
            self._board_row.setVisible(False)
            return
        library = self._board_library() if self._board_library is not None else None
        self._board_files = library.resolve(board_id) if library is not None else []
        self._schematic_files = library.resolve_schematic(board_id) if library is not None else []
        self._board_row.setVisible(True)

        has_schematic = bool(self._schematic_files)
        self.open_schematic_button.setEnabled(has_schematic and self._open_schematic is not None)
        if self._board_files:
            formats = ", ".join(sorted({b.format for b in self._board_files}))
            schematic = " · 📄 schematic" if has_schematic else ""
            self.board_label.setText(f"▦ Board {board_id} — in library ({formats}){schematic}")
            self.open_board_button.setEnabled(self._open_board is not None)
        elif has_schematic:
            # No boardview, but the schematic is here — still worth surfacing.
            self.board_label.setText(f"▦ Board {board_id} — schematic only, no boardview")
            self.open_board_button.setEnabled(False)
        else:
            self.board_label.setText(f"▦ Board {board_id} — not in library")
            self.open_board_button.setEnabled(False)

    def open_board_for_selected(self) -> bool:
        """Open the selected job's board view. False when there's nothing to open."""
        board = preferred_board_file(self._board_files)
        if board is None or self._open_board is None:
            return False
        return self._open_board(board.path)

    def open_schematic_for_selected(self) -> bool:
        """Open the selected job's schematic PDF. False when there's none."""
        if not self._schematic_files or self._open_schematic is None:
            return False
        return self._open_schematic(self._schematic_files[0].path)

    def _update_history(self, job: Job | None) -> None:
        """Show a 'seen before' hint when prior jobs match this board."""
        related = self._store.find_related(job) if job is not None else []
        if not related:
            self.history_label.clear()
            self.history_label.setVisible(False)
            return
        basis = "serial" if job.serial.strip() else "model"
        ids = ", ".join(f"#{j.id}" for j in related[:5])
        more = "…" if len(related) > 5 else ""
        plural = "job" if len(related) == 1 else "jobs"
        self.history_label.setText(
            f"⟲ Seen before — {len(related)} prior {plural} for this {basis} ({ids}{more})."
        )
        self.history_label.setToolTip(
            "\n".join(f"#{j.id}  {j.device} — {j.status}" for j in related)
        )
        self.history_label.setVisible(True)
