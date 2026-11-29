"""
Pick files to import into each of several sessions and import them.

The dialog matches files to sessions by a key, and the helpers import a plan
into session files on disk without opening them in the application.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import os
import re
from collections.abc import Callable
from typing import NamedTuple

from qtpy.QtCore import QPoint, Qt
from qtpy.QtGui import QColor, QMouseEvent, QPaintEvent
from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
    QStylePainter,
    QTableWidgetItem,
    QWidget,
)

from .. import parallel
from ..commands.session import Session
from ..formats.session import session_save_path
from ..formats.tomogram_matching import detect_key, match_tomograms, scan_files
from ..geometry import Geometry
from ..pipeline._utils import natural_sort_key, strip_extension
from ..settings import Settings
from ..stylesheets import Colors
from ..widgets.dock import CheckableMenu, style_popup
from ..widgets.segmented_control import SegmentedControl
from ..widgets.settings import create_setting_widget, get_widget_value
from .link_tomograms import LinkTomogramsDialog, _field_label

__all__ = ["AddToSessionsDialog"]

_SELECT_ALL, _DESELECT_ALL = "select all", "deselect all"


class _AddResult(NamedTuple):
    """Written path and objects added per session, and the sessions that failed."""

    paths: dict[str, str]
    added: dict[str, int]
    errors: dict[str, str]


def _imported_from(geometry: Geometry, sources: set[str]) -> bool:
    """Return whether *geometry* is itself an import of one of *sources*.

    Parameters
    ----------
    geometry : Geometry
        Geometry to check.
    sources : set of str
        Real paths of the source files.

    Returns
    -------
    bool
        True for the object an import created, False for its copies and
        merges.
    """
    meta = geometry._meta
    return meta.get("source") in sources and meta.get("source_uuid") == geometry.uuid


def _save_target(session_path: str) -> str:
    """Return the path *session_path* saves to, refusing one another file holds.

    Parameters
    ----------
    session_path : str
        Session file to save.

    Returns
    -------
    str
        Path the session is written to.

    Raises
    ------
    FileExistsError
        If the session is saved under another path that already exists.
    """
    target = session_save_path(session_path)
    if target != session_path and os.path.exists(target):
        raise FileExistsError(f"{target} already exists")
    return target


def _add_to_session(
    session_path: str,
    files: list[str],
    sampling_rate: float | None = None,
    offset: float = 0.0,
    replace: bool = False,
) -> tuple[str, int]:
    """Import *files* into the session file at *session_path*.

    Parameters
    ----------
    session_path : str
        Session file to read and rewrite.
    files : list of str
        Files to import.
    sampling_rate : float, optional
        Sampling rate applied to the imported points. Defaults to the
        file's own.
    offset : float, optional
        Offset subtracted after scaling.
    replace : bool, optional
        Remove the objects earlier imports of the same files created
        first, keeping their copies and merges.

    Returns
    -------
    tuple of (str, int)
        Path written and number of objects added.

    Raises
    ------
    FileExistsError
        If the session is saved under another path that already exists.
    """
    _save_target(session_path)
    session = Session(quiet=True)
    session.load_session(session_path)

    if replace:
        sources = {os.path.realpath(f) for f in files}
        stale = [g for g in session.resolve("*") if _imported_from(g, sources)]
        session.remove(stale)

    added = 0
    for filepath in files:
        added += len(
            session.open(
                filepath,
                offset=offset,
                scale=sampling_rate,
                sampling_rate=sampling_rate,
            )
        )
    return session.save_session(session_path), added


def _add_to_sessions(
    plan: dict[str, list[str]],
    sampling_rate: float | None = None,
    offset: float = 0.0,
    replace: bool = False,
) -> _AddResult:
    """Import the files planned for each session path into that session file.

    Parameters
    ----------
    plan : dict
        Maps session paths to the files to import into them.
    sampling_rate : float, optional
        Sampling rate applied to the imported points.
    offset : float, optional
        Offset subtracted after scaling.
    replace : bool, optional
        Remove earlier imports of the same files first.

    Returns
    -------
    _AddResult
        Written paths, objects added and error messages per session.
    """
    result = _AddResult({}, {}, {})
    for i, (session_path, files) in enumerate(plan.items()):
        parallel.report_progress(
            current=i, total=len(plan), message=os.path.basename(session_path)
        )
        try:
            written, added = _add_to_session(
                session_path, files, sampling_rate, offset, replace
            )
        except Exception as exc:
            result.errors[session_path] = str(exc)
            continue
        result.paths[session_path] = written
        result.added[written] = added
    return result


def _colliding_targets(paths: list[str]) -> dict[str, str]:
    """Return an error for every session whose save target another one shares.

    Parameters
    ----------
    paths : list of str
        Session paths to check.

    Returns
    -------
    dict
        Maps each colliding session path to an error message.
    """
    groups = {}
    for path in paths:
        target = os.path.realpath(session_save_path(path))
        groups.setdefault(target, []).append(path)
    return {
        path: f"{target} is the save target of {len(group)} sessions"
        for target, group in groups.items()
        if len(group) > 1
        for path in group
    }


def _add_totals(plan: dict[str, list[str]], done: list[str]) -> tuple[int, int]:
    """Count the planned files and the sessions of the finished sessions.

    Parameters
    ----------
    plan : dict
        Maps session paths to the files planned for them.
    done : list of str
        Session paths whose import finished.

    Returns
    -------
    tuple of (int, int)
        Number of files and number of sessions.
    """
    return sum(len(plan[s]) for s in done), len(done)


class _FileMenu(CheckableMenu):
    """Checkable menu that also stays open for Select all and Deselect all."""

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        action = self.actionAt(event.position().toPoint())
        if action is not None and action.data() in (_SELECT_ALL, _DESELECT_ALL):
            action.trigger()
            return None
        return super().mouseReleaseEvent(event)


class _FilesButton(QPushButton):
    """Button drawn as a combo box whose menu ticks files on and off.

    Parameters
    ----------
    on_change : callable
        Called with the button and either None after a tick or the files
        chosen through Choose files.
    """

    def __init__(self, on_change: Callable):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(self.showPopup)
        # A QComboBox subclass opens Qt's native empty popup on macOS instead.
        self._look = QComboBox(self)
        self._look.hide()
        self._on_change = on_change
        self._candidates, self._chosen = [], []
        self._summary = ""
        self._menu = None

    def set_files(self, candidates: list[str], chosen: list[str]) -> None:
        """Set the files on offer and which of them are ticked."""
        self._candidates = list(candidates)
        self._chosen = [p for p in candidates if p in chosen]
        self._show()
        return None

    def chosen(self) -> list[str]:
        """Return the ticked files."""
        return list(self._chosen)

    def menu(self) -> CheckableMenu:
        """Build the menu of files without showing it."""
        menu = style_popup(_FileMenu())
        files = []
        for path in self._candidates:
            action = menu.addAction(os.path.basename(path))
            action.setCheckable(True)
            action.setChecked(path in self._chosen)
            action.setToolTip(path)
            action.toggled.connect(lambda on, p=path: self._tick(p, on))
            files.append(action)
        if files:
            menu.addSeparator()
            for label, role, on in (
                ("Select all", _SELECT_ALL, True),
                ("Deselect all", _DESELECT_ALL, False),
            ):
                action = menu.addAction(label)
                action.setData(role)
                action.triggered.connect(
                    lambda _, on=on: [a.setChecked(on) for a in files]
                )
        menu.addAction("Choose files…").triggered.connect(self._choose)
        menu.setMinimumWidth(self.width())
        self._menu = menu
        return menu

    def showPopup(self) -> None:
        """Show the menu below the button."""
        self.menu().exec(self.mapToGlobal(QPoint(0, self.height())))
        return None

    def _tick(self, path: str, on: bool) -> None:
        if on and path not in self._chosen:
            self._chosen = [
                p for p in self._candidates if p in self._chosen or p == path
            ]
        elif not on and path in self._chosen:
            self._chosen.remove(path)
        self._show()
        self._on_change(self, None)
        return None

    def _choose(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose Files")
        if paths:
            self._on_change(self, paths)
        return None

    def _show(self) -> None:
        names = ", ".join(os.path.basename(p) for p in self._chosen)
        self._summary = names or "None"
        self.setToolTip("\n".join(self._chosen))
        self.update()
        return None

    def paintEvent(self, event: QPaintEvent) -> None:
        self._look.resize(self.size())
        option = QStyleOptionComboBox()
        self._look.initStyleOption(option)
        option.rect = self.rect()
        if self.underMouse():
            option.state |= QStyle.StateFlag.State_MouseOver
        if self.isDown():
            option.state |= QStyle.StateFlag.State_Sunken
        option.currentText = self.fontMetrics().elidedText(
            self._summary, Qt.TextElideMode.ElideRight, self.width() - 40
        )
        painter = QStylePainter(self)
        style = self._look.style()
        style.drawComplexControl(
            QStyle.ComplexControl.CC_ComboBox, option, painter, self._look
        )
        style.drawControl(
            QStyle.ControlElement.CE_ComboBoxLabel, option, painter, self._look
        )
        return None


class AddToSessionsDialog(LinkTomogramsDialog):
    """Choose the files to import into each of several session files.

    Parameters
    ----------
    session_paths : list of str
        Session files to import into.
    parent : QWidget, optional
        Parent widget.
    """

    def __init__(self, session_paths: list[str], parent: QWidget | None = None):
        self._candidates, self._chosen, self._added = {}, {}, {}
        self._key_valid = True
        super().__init__(session_paths, parent)
        self.setWindowTitle("Add to Sessions")
        self.resize(760, 640)
        self.table.setHorizontalHeaderLabels(["Session", "Status", "Files"])
        self.footer.accept_button.setText("Add")
        self.folder_picker.path_input.setPlaceholderText("Folder with files")

    def plan(self) -> dict[str, list[str]]:
        """Return the ticked files per session, leaving out sessions without."""
        return {s: list(f) for s, f in self._chosen.items() if f}

    def options(self) -> dict:
        """Return the sampling rate, offset and replace flag chosen for the import."""
        sampling_rate, offset = self._manual_values()
        return {
            "sampling_rate": sampling_rate,
            "offset": offset or 0.0,
            "replace": self.replace.isChecked(),
        }

    def accept(self) -> None:
        Settings.ui.last_add_folder = self._folder()
        QDialog.accept(self)
        return None

    def _initial_folder(self) -> str | None:
        return Settings.ui.last_add_folder or None

    def files_button(self, row: int) -> _FilesButton:
        """Return the Files button of a table row."""
        return self.table.cellWidget(row, 2)

    def _setup_ui(self) -> None:
        super()._setup_ui()
        return self._add_options()

    def _add_options(self) -> None:
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)

        self.import_mode = SegmentedControl(["Auto", "Manual"], default=0)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(16)
        mode_row.addWidget(self.import_mode)
        grid.addWidget(_field_label("Import"), 0, 0)
        grid.addLayout(mode_row, 0, 1)

        self.manual = QWidget()
        fields = QHBoxLayout(self.manual)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(8)
        self.overrides = {}
        for name, low, default in (
            ("Sampling rate", 1e-8, 1.0),
            ("Offset", -1e32, 0.0),
        ):
            edit = create_setting_widget(
                {
                    "label": name,
                    "type": "text",
                    "min": low,
                    "max": 1e32,
                    "default": default,
                }
            )
            edit.setFixedWidth(72)
            edit.setStyleSheet("padding: 0px 8px;")
            edit.textChanged.connect(self._check_accept)
            fields.addWidget(_field_label(name))
            fields.addWidget(edit)
            fields.addSpacing(16)
            self.overrides[name] = edit
        fields.addStretch(1)
        self.manual.setVisible(False)
        self.import_mode.selectionChanged.connect(self._on_mode)
        mode_row.addWidget(self.manual)
        mode_row.addStretch(1)

        self.replace = QCheckBox("Replace objects imported from the same file")
        grid.addWidget(self.replace, 1, 1)

        layout = self.layout()
        layout.insertSpacing(layout.indexOf(self.footer), 16)
        layout.insertLayout(layout.indexOf(self.footer), grid)
        return None

    def _manual_values(self) -> tuple[float | None, float | None]:
        if self.import_mode.currentText() != "Manual":
            return None, 0.0
        values = []
        for field in self.overrides.values():
            try:
                values.append(get_widget_value(field))
            except ValueError:
                values.append(None)
        rate = values[0] if values[0] is not None and values[0] > 0 else None
        return rate, values[1]

    def _on_mode(self, text: str) -> None:
        self.manual.setVisible(text == "Manual")
        return self._check_accept()

    def _check_accept(self) -> None:
        manual = self.import_mode.currentText() == "Manual"
        valid = not manual or None not in self._manual_values()
        self.footer.accept_button.setEnabled(valid and self._key_valid)
        return None

    def _rescan(self) -> None:
        scan = (self._folder(), self.subfolders.isChecked())
        if scan == self._scanned:
            return None
        self._scanned = scan
        self._order = None
        folder, recursive = scan
        self._tomograms = scan_files(folder, recursive) if folder else []
        self._chosen, self._added = {}, {}
        if self.key_input.isModified():
            return self._rematch()
        return self._detect()

    def _detect(self) -> None:
        found = detect_key(
            self._sessions,
            self._tomograms,
            self._root(),
            case_sensitive=self.case_sensitive.isChecked(),
            several=True,
        )
        self.key_input.blockSignals(True)
        self.key_input.setText(found or "")
        self.key_input.blockSignals(False)
        return self._rematch()

    def _rematch(self) -> None:
        try:
            matches = match_tomograms(
                self._sessions,
                self._tomograms,
                root=self._root(),
                key=self.key_input.text(),
                case_sensitive=self.case_sensitive.isChecked(),
            )
        except re.error as e:
            self._key_valid = False
            self._set_caption(f"Invalid pattern: {e}", Colors.ERROR)
            return self._check_accept()

        self._key_valid = True
        self._check_accept()
        self._candidates = {
            m.session: list(m.candidates)
            + [p for p in self._added.get(m.session, []) if p not in m.candidates]
            for m in matches
        }
        # Files picked by hand outlive a rematch; everything else is retaken.
        self._chosen = {s: list(f) for s, f in self._candidates.items()}
        self._rows = sorted(self._sessions, key=natural_sort_key)

        example = next((s for s in self._rows if self._candidates[s]), None)
        text = "Example: no match yet"
        if example is not None:
            names = ", ".join(os.path.basename(f) for f in self._candidates[example])
            text = f"Example: {strip_extension(os.path.basename(example))}  →  {names}"
        self._set_caption(text, Colors.TEXT_MUTED)
        self._populate()
        return self._refresh()

    def _populate(self) -> None:
        self.table.setRowCount(len(self._rows))
        metrics = self.table.fontMetrics()
        width = metrics.horizontalAdvance("Session")
        for i, session in enumerate(self._rows):
            item = QTableWidgetItem(strip_extension(os.path.basename(session)))
            item.setToolTip(session)
            width = max(width, metrics.horizontalAdvance(item.text()))
            self.table.setItem(i, 0, item)
            self.table.setItem(i, 1, QTableWidgetItem())
            if not isinstance(self.files_button(i), _FilesButton):
                self.table.setCellWidget(i, 2, _FilesButton(self._on_files))
            button = self.files_button(i)
            button.setProperty("session", session)
            button.set_files(self._candidates[session], self._chosen[session])
        self.table.horizontalHeader().resizeSection(0, width + 48)
        return None

    def _on_files(self, button: _FilesButton, added: list[str] | None) -> None:
        session = button.property("session")
        if added:
            candidates, chosen = self._candidates[session], self._chosen[session]
            known = self._added.setdefault(session, [])
            known += [p for p in added if p not in known]
            candidates += [p for p in added if p not in candidates]
            chosen += [p for p in added if p not in chosen]
            button.set_files(candidates, chosen)
        else:
            self._chosen[session] = button.chosen()
        return self._refresh()

    def _refresh(self) -> None:
        for i, session in enumerate(self._rows):
            count = len(self._chosen.get(session, []))
            item = self.table.item(i, 1)
            item.setText({0: "No files", 1: "1 file"}.get(count, f"{count} files"))
            color = Colors.WARNING if count == 0 else Colors.TEXT_SECONDARY
            item.setForeground(QColor(color))
        files = sum(len(v) for v in self._chosen.values())
        sessions = sum(bool(v) for v in self._chosen.values())
        self.footer.set_info(f"Adds {files} files to {sessions} sessions")
        return None
