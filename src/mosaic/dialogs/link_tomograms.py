"""
Dialog linking session files to tomograms in a folder.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import os

from qtpy.QtCore import Qt
from qtpy.QtGui import QColor, QWheelEvent
from qtpy.QtWidgets import QComboBox, QFileDialog, QTableWidgetItem, QWidget

from ..formats.session import read_session_meta
from ..formats.tomogram_matching import (
    NO_TOMOGRAM,
    LinkRow,
    build_rows,
    entries,
    initial_folder,
    is_warning,
    pending_changes,
    resolve_note,
    scan_tomograms,
    status_text,
)
from ..path_display import display_path, display_paths, set_path_text
from ..pipeline._utils import natural_sort_key, strip_extension
from ..settings import Settings
from ..stylesheets import Colors
from .session_match import _SessionMatchDialog

__all__ = ["LinkTomogramsDialog"]

_CHOOSE_FILE = object()


def _read_link(path: str) -> str | None:
    try:
        return read_session_meta(path).get("tomogram")
    except (OSError, ValueError):
        return None


class _Combo(QComboBox):
    """Combo box that leaves wheel events to the table."""

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()
        return None


class LinkTomogramsDialog(_SessionMatchDialog):
    """Match sessions to tomograms in a folder and choose the links to write.

    Parameters
    ----------
    session_paths : list of str
        Session files to link.
    parent : QWidget, optional
        Parent widget.
    """

    def __init__(self, session_paths: list[str], parent: QWidget | None = None):
        self._links = {p: _read_link(p) for p in session_paths}
        self._choices = {}
        self._order = None
        super().__init__(session_paths, parent)
        self.setWindowTitle("Link Tomograms")
        self.resize(720, 560)
        self.table.setHorizontalHeaderLabels(["Session", "Status", "Tomogram"])
        self.footer.accept_button.setText("Apply")
        self.folder_picker.path_input.setPlaceholderText("Tomogram folder")

    def rows(self) -> list[LinkRow]:
        """Return the rows in display order."""
        return self._rows

    def changes(self) -> dict[str, str | None]:
        """Return the links Apply writes."""
        return pending_changes(self._rows)

    def accept(self) -> None:
        Settings.ui.last_tomogram_folder = self._folder()
        super().accept()
        return None

    def _initial_folder(self) -> str | None:
        return initial_folder(self._links, Settings.ui.last_tomogram_folder)

    def _scan(self, folder: str, recursive: bool) -> list[str]:
        self._order = None
        return scan_tomograms(folder, recursive) if folder else []

    def _rematch(self) -> None:
        matches = self._match()
        if matches is None:
            return None

        matched = sorted(
            (m for m in matches if m.status == "matched"),
            key=lambda m: natural_sort_key(m.session),
        )
        text = "Example: no match yet"
        if matched:
            stem = strip_extension(os.path.basename(matched[0].session))
            name = display_path(matched[0].tomogram, root=self._root())
            text = f"Example: {stem}  →  {name}"
        self._set_caption(text, Colors.TEXT_MUTED)

        self._rows = build_rows(matches, self._links)
        if self._order:
            self._rows.sort(key=lambda r: self._order.index(r.session))
        self._order = [r.session for r in self._rows]
        for row in self._rows:
            row.selection = self._choices.get(row.session, row.selection)
        self._populate()
        return self._refresh()

    def _populate(self) -> None:
        self.table.setRowCount(len(self._rows))
        metrics = self.table.fontMetrics()
        width = metrics.horizontalAdvance("Session")
        for i, row in enumerate(self._rows):
            session = QTableWidgetItem()

            set_path_text(session, os.path.splitext(row.session)[0], width=220)
            session.setToolTip(row.session)
            width = max(width, metrics.horizontalAdvance(session.text()))
            self.table.setItem(i, 0, session)
            self.table.setItem(i, 1, QTableWidgetItem())

            if self._combo(i) is None:
                combo = _Combo()
                combo.setPlaceholderText("Choose…")
                combo.currentIndexChanged.connect(
                    lambda index, i=i: self._on_selected(i, index)
                )
                self.table.setCellWidget(i, 2, combo)
            self._fill_combo(self._combo(i), row)
        self.table.horizontalHeader().resizeSection(0, width + 48)
        return None

    def _fill_combo(self, combo: QComboBox, row: LinkRow) -> None:
        paths = entries(row)
        labels = display_paths(paths, root=self._root())

        combo.blockSignals(True)
        combo.clear()
        for path, label in zip(paths, labels):
            suffix = " (current)" if path == row.current else ""
            combo.addItem(label + suffix, path)
        combo.insertSeparator(combo.count())
        combo.addItem("Choose file…", _CHOOSE_FILE)
        combo.addItem("None", NO_TOMOGRAM)
        combo.setCurrentIndex(
            -1 if row.selection is None else combo.findData(row.selection)
        )
        combo.setToolTip(row.selection or "")
        combo.blockSignals(False)
        return None

    def _on_selected(self, i: int, index: int) -> None:
        row, combo = self._rows[i], self._combo(i)
        selection = combo.itemData(index)
        if selection is _CHOOSE_FILE:
            selection, _ = QFileDialog.getOpenFileName(
                self, "Choose Tomogram", self._root() or ""
            )
            selection = selection or row.selection
            if selection == row.selection:
                self._fill_combo(combo, row)
                return None

        row.selection = self._choices[row.session] = selection
        self._fill_combo(combo, row)
        return self._refresh()

    def _combo(self, i: int) -> QComboBox:
        return self.table.cellWidget(i, 2)

    def _status(self, i: int) -> str:
        return self.table.item(i, 1).text()

    def _refresh(self) -> None:
        chosen = bool(self._root())
        for i, row in enumerate(self._rows):
            item = self.table.item(i, 1)
            item.setText(status_text(row) if chosen else "")
            color = Colors.WARNING if is_warning(row) else Colors.TEXT_SECONDARY
            item.setForeground(QColor(color))
        self.footer.set_info(resolve_note(self._rows) if chosen else None)
        return None
