"""
Dialog base matching session files to files in a folder by a key.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import re

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from ..formats.tomogram_matching import Match, detect_key, match_tomograms
from ..stylesheets import Colors, Typography
from ..widgets import DialogFooter
from ..widgets.path_selector import PathSelector

__all__ = []


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(
        f"color: {Colors.TEXT_SECONDARY}; font-size: {Typography.LABEL}px;"
    )
    return label


class _SessionMatchDialog(QDialog):
    """Match sessions to the files of a folder by a key, one table row each.

    Subclasses scan the folder in ``_scan``, show the matches in ``_rematch``
    and pick the initial folder in ``_initial_folder``.

    Parameters
    ----------
    session_paths : list of str
        Session files to match.
    parent : QWidget, optional
        Parent widget.
    """

    _several = False

    def __init__(self, session_paths: list[str], parent: QWidget | None = None):
        super().__init__(parent)
        self._sessions = list(session_paths)
        self._scanned = None
        self._tomograms = []
        self._rows = []

        self._setup_ui()

        folder = self._initial_folder()
        if folder:
            self.set_folder(folder)
        else:
            self._rematch()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setSpacing(0)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(1, 1)

        self.folder_picker = PathSelector(mode="directory")
        grid.addWidget(_field_label("Folder"), 0, 0)
        grid.addWidget(self.folder_picker, 0, 1)

        self.subfolders = QCheckBox("Search subfolders")
        grid.addWidget(self.subfolders, 1, 1)

        self.key_input = QLineEdit()
        self.key_input.setFixedHeight(Colors.WIDGET_HEIGHT)

        self.key_input.setStyleSheet("padding: 0px 8px;")
        self.key_input.setPlaceholderText(r"Regular expression, e.g. TS_\d+")
        self.detect_button = QPushButton("Detect")
        self.detect_button.setAutoDefault(False)
        self.detect_button.setFixedHeight(Colors.WIDGET_HEIGHT)
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        key_row.addWidget(self.key_input, 1)
        key_row.addWidget(self.detect_button)
        grid.addWidget(_field_label("Key"), 2, 0)
        grid.addLayout(key_row, 2, 1)

        self.case_sensitive = QCheckBox("Case sensitive")
        grid.addWidget(self.case_sensitive, 3, 1)

        self.caption = QLabel()
        self.caption.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        grid.addWidget(self.caption, 4, 1)
        layout.addLayout(grid)
        layout.addSpacing(16)

        self.folder_picker.path_input.editingFinished.connect(self._rescan)
        self.folder_picker.path_input.textChanged.connect(self._on_folder_text)
        self.subfolders.toggled.connect(self._rescan)
        self.key_input.textChanged.connect(self._rematch)
        self.detect_button.clicked.connect(self._detect)
        self.case_sensitive.toggled.connect(self._rematch)

        self.table = QTableWidget(0, 3)
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        row_height = Colors.WIDGET_HEIGHT + 12
        rows = self.table.verticalHeader()
        rows.hide()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(row_height)

        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setFixedHeight(Colors.WIDGET_HEIGHT)
        header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        status_width = self.table.fontMetrics().horizontalAdvance("99 candidates")
        header.resizeSection(1, status_width + 48)

        margin = (row_height - Colors.WIDGET_HEIGHT) // 2
        self.table.setStyleSheet(
            f"""
            QTableWidget::item {{
                padding-left: 8px;
            }}
            QTableWidget::item:hover {{
                background: transparent;
            }}
            QTableWidget QHeaderView::section {{
                background: {Colors.BG_SECONDARY};
                padding-left: 8px;
            }}
            QComboBox {{
                margin: {margin}px 8px {margin}px 0px;
            }}
            """
        )
        layout.addWidget(self.table, 1)

        self.footer = DialogFooter(info_text="", dialog=self, margin=(0, 8, 0, 0))
        self.footer.accept_button.setAutoDefault(False)
        self.footer.reject_button.setAutoDefault(False)
        layout.addWidget(self.footer)
        return None

    def set_folder(self, path: str, recursive: bool = False) -> None:
        """Scan ``path`` for files and rematch."""
        for widget in (self.folder_picker.path_input, self.subfolders):
            widget.blockSignals(True)
        self.folder_picker.set_path(path)
        self.subfolders.setChecked(recursive)
        for widget in (self.folder_picker.path_input, self.subfolders):
            widget.blockSignals(False)
        return self._rescan()

    def set_key(self, text: str) -> None:
        """Match by the regular expression ``text``, kept on rescans."""
        self.key_input.setText(text)
        self.key_input.setModified(True)
        return None

    def _folder(self) -> str:
        return self.folder_picker.get_path().strip()

    def _root(self) -> str | None:
        return (self._scanned[0] or None) if self._scanned else None

    def _on_folder_text(self) -> None:
        if not self.folder_picker.path_input.isModified():
            self._rescan()
        return None

    def _rescan(self) -> None:
        scan = (self._folder(), self.subfolders.isChecked())
        if scan == self._scanned:
            return None

        self._scanned = scan
        self._tomograms = self._scan(*scan)
        if self.key_input.isModified():
            return self._rematch()
        return self._detect()

    def _detect(self) -> None:
        found = detect_key(
            self._sessions,
            self._tomograms,
            self._root(),
            case_sensitive=self.case_sensitive.isChecked(),
            several=self._several,
        )
        self.key_input.blockSignals(True)
        self.key_input.setText(found or "")
        self.key_input.blockSignals(False)
        return self._rematch()

    def _match(self) -> list[Match] | None:
        """Match the sessions by the key, or show the pattern error and return None."""
        try:
            return match_tomograms(
                self._sessions,
                self._tomograms,
                root=self._root(),
                key=self.key_input.text(),
                case_sensitive=self.case_sensitive.isChecked(),
            )
        except re.error as e:
            self._set_caption(f"Invalid pattern: {e}", Colors.ERROR)
            return None

    def _set_caption(self, text: str, color: str) -> None:
        self.caption.setText(text)
        self.caption.setStyleSheet(
            f"color: {color}; font-size: {Typography.CAPTION}px;"
        )
        return None
