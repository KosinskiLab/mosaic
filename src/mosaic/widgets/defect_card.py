"""
Card over the viewport that steps through a mesh's defects.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from qtpy.QtCore import QPoint, QRect, QSize, Qt, Signal
from qtpy.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .container_list import shown_defects
from .viewport_hud import HUD_STYLE, ViewportHUD

if TYPE_CHECKING:
    from ..geometry import Geometry
    from .defect_highlight import DefectHighlight

__all__ = ["DefectCard"]


class DefectCard(ViewportHUD):
    """Shows one defect of a mesh at a time, with stepping and Fix.

    Parameters
    ----------
    parent : QWidget or None
        Transient parent, the main window.
    highlight : DefectHighlight
        Highlight the card shows its defect with.
    render : callable
        Redraws the scene and resyncs the object lists.
    resolve : callable
        Returns the geometry currently holding a uuid, or None.
    """

    closed = Signal()

    def __init__(
        self,
        parent: QWidget | None,
        highlight: "DefectHighlight",
        render: Callable[[], object],
        resolve: Callable[[str], "Geometry | None"],
    ):
        super().__init__(parent)
        self.highlight = highlight
        self._render = render
        self._resolve = resolve
        self._geometry = None
        self._model = None
        self._index = 0
        self.setStyleSheet(HUD_STYLE)

        column = QVBoxLayout(self)
        column.setContentsMargins(10, 6, 6, 8)
        column.setSpacing(6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        self._name, self._what, self._index_label, self._status = (
            self._value() for _ in range(4)
        )
        close = self._button("✕", "close")
        for row, (key, value) in enumerate(
            (
                ("Object", self._name),
                ("Defect", self._what),
                ("Index", self._index_label),
                ("Status", self._status),
            )
        ):
            grid.addWidget(QLabel(key), row, 0)
            grid.addWidget(value, row, 1)
        grid.addWidget(close, 0, 2, Qt.AlignmentFlag.AlignTop)
        grid.setColumnStretch(1, 1)
        column.addLayout(grid)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 4, 0)
        actions.setSpacing(4)
        self._prev, self._next, self._fix = (
            self._button("‹"),
            self._button("›"),
            self._button("Fix"),
        )
        for button in (self._prev, self._next, self._fix):
            actions.addWidget(button, 1)
        column.addLayout(actions)

        self._prev.clicked.connect(lambda: self.step(-1))
        self._next.clicked.connect(lambda: self.step(1))
        close.clicked.connect(self.close_card)
        self.hide()

    @staticmethod
    def _value() -> QLabel:
        label = QLabel()
        label.setObjectName("value")
        return label

    @staticmethod
    def _button(text: str, name: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    @property
    def geometry(self) -> "Geometry | None":
        """Geometry the card shows, or None when closed."""
        return self._geometry

    @property
    def index(self) -> int:
        """Position of the shown entry among the mesh's shown defects."""
        return self._index

    @property
    def label(self) -> str:
        """Name of the shown defect."""
        return self._what.text()

    @property
    def status(self) -> str:
        """State of the shown defect."""
        return self._status.text()

    def sizeHint(self) -> QSize:
        return QSize(180, super().sizeHint().height())

    def anchor(self, viewport: QRect, size: QSize) -> QPoint:
        return QPoint(
            viewport.left() + int(0.08 * viewport.width()),
            viewport.center().y() - size.height() // 2,
        )

    def open(self, geometry: "Geometry") -> None:
        """Show ``geometry``'s first defect.

        Parameters
        ----------
        geometry : Geometry
            Mesh whose defects to step through.
        """
        self._geometry, self._model, self._index = geometry, geometry.model, 0
        name = geometry._meta.get("name", "")
        metrics = self._name.fontMetrics()
        self._name.setText(metrics.elidedText(name, Qt.TextElideMode.ElideRight, 100))
        self._show_current()
        self.show()
        self._reposition()
        return None

    def step(self, delta: int) -> None:
        """Move ``delta`` entries on, wrapping around.

        Parameters
        ----------
        delta : int
            Entries to move; negative moves back.
        """
        entries = shown_defects(self._model)
        if not entries:
            return None
        self._index = (self._index + delta) % len(entries)
        self._show_current()
        return None

    def refresh(self) -> None:
        """Re-read the shown defects, for example after a kind was unticked."""
        if self._geometry is not None:
            self._show_current()
        return None

    def close_card(self) -> None:
        """Hide the card and its highlight."""
        if self._geometry is None:
            return None
        self._geometry = self._model = None
        self.highlight.hide()
        self.hide()
        self.closed.emit()
        self._render()
        return None

    def close_if_stale(self) -> None:
        """Close when the mesh was removed or replaced by something else."""
        geometry = self._geometry
        if geometry is None:
            return None
        if self._resolve(geometry.uuid) is not geometry or geometry.model is not (
            self._model
        ):
            self.close_card()
        return None

    def _set_status(self, text: str, name: str = "value") -> None:
        self._status.setText(text)
        self._status.setObjectName(name)
        self._status.setStyleSheet("")
        return None

    def _show_current(self) -> None:
        from ..meshing.defects.check import KINDS

        entries = shown_defects(self._model)
        several = len(entries) > 1
        self._prev.setEnabled(several)
        self._next.setEnabled(several)
        self._fix.setEnabled(bool(entries))
        if not entries:
            self.highlight.hide()
            self._what.setText("None left")
            self._index_label.setText("")
            self._set_status("")
            self._render()
            return None

        self._index = min(self._index, len(entries) - 1)
        defect = entries[self._index]
        model = self._model
        self.highlight.show(model.vertices, model.triangles, defect)
        self._what.setText(KINDS[defect.kind].label)
        self._index_label.setText(f"{self._index + 1} of {len(entries)}")
        self._set_status("Open")
        self._render()
        return None
