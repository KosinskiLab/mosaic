"""
Card over the viewport that steps through a mesh's defects.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np
from qtpy.QtCore import QPoint, QRect, QSize, Qt, QTimer, QVariantAnimation, Signal
from qtpy.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..stylesheets import Colors
from .container_list import shown_defects
from .viewport_hud import HUD_STYLE, ViewportHUD

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from ..geometry import Geometry
    from ..interactor import DataContainerInteractor
    from ..meshing.defects.check import MeshDefect
    from ..meshing.defects.fix import FixResult
    from .defect_highlight import DefectHighlight

__all__ = ["DefectCard", "connect_defect_card"]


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
    scene : callable, optional
        Returns the geometries to fade while the card is open.
    fade : float, optional
        Opacity of the faded scene, by default 0.2. The area around the shown
        defect stays opaque.
    """

    closed = Signal()
    mesh_replaced = Signal(object)

    def __init__(
        self,
        parent: QWidget | None,
        highlight: "DefectHighlight",
        render: Callable[[], object],
        resolve: Callable[[str], "Geometry | None"],
        scene: Callable[[], "Iterable[Geometry]"] = tuple,
        fade: float = 0.2,
    ):
        from .defect_highlight import DefectHighlight

        super().__init__(parent)
        self.highlight = highlight
        self._leftover = DefectHighlight(highlight.renderer)
        self._render = render
        self._resolve = resolve
        self._scene = scene
        self._fade_to = fade
        self._faded: list[tuple[object, Geometry]] = []
        self._geometry = None
        self._model = None
        self._index = 0
        self._fixed = False
        self._job: tuple[str, Geometry] | None = None
        self._watching = False
        self.setStyleSheet(HUD_STYLE)

        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setInterval(1300)
        self._fade = QVariantAnimation(self)
        self._fade.setStartValue(0.55)
        self._fade.setEndValue(0.0)
        self._fade.setDuration(700)
        self._hold.timeout.connect(self._fade.start)
        self._fade.valueChanged.connect(self._set_glow)
        self._fade.finished.connect(self._end_glow)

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
        self._fix_all = self._button("Fix all", "flat")
        index = QHBoxLayout()
        index.setSpacing(6)
        index.addWidget(self._index_label, 1)
        index.addWidget(self._fix_all)
        for row, (key, value) in enumerate(
            (
                ("Object", self._name),
                ("Defect", self._what),
                ("Index", index),
                ("Status", self._status),
            )
        ):
            grid.addWidget(QLabel(key), row, 0)
            if value is index:
                grid.addLayout(index, row, 1, 1, 2)
            else:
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
        self._fix.clicked.connect(self.fix)
        self._fix_all.clicked.connect(self.fix_all)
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
        self._fade_scene()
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
        if self._fixed:
            # The fixed entry is gone, so the current index already points on.
            delta = min(delta, 0)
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
        self._stop_glow()
        self._restore_scene()
        self._geometry = self._model = None
        self.highlight.hide()
        self._leftover.hide()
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

    def fix(self) -> None:
        """Fix the shown defect in the background."""
        from ..meshing.defects.check import KINDS

        entries = shown_defects(self._model)
        if self._geometry is None or not entries:
            return None
        defect = entries[self._index]
        label = KINDS[defect.kind].label
        self._submit(f"Fix {label}", _fix_or_none, defect)
        return None

    def fix_all(self) -> None:
        """Fix every shown defect of the mesh in one background job."""
        entries = shown_defects(self._model)
        if self._geometry is None or not entries:
            return None
        model = self._model
        self._stop_glow()
        self.highlight.show(
            model.vertices,
            model.triangles,
            _together(entries),
            aim=False,
            base_color=self._base_color(),
        )
        low, high = model.vertices.min(axis=0), model.vertices.max(axis=0)
        self.highlight.renderer.ResetCamera(*np.column_stack([low, high]).ravel())
        self._what.setText("All shown")
        self._index_label.setText(f"{len(entries):,}")
        self._render()
        kinds = {d.kind for d in entries}
        self._submit("Fix all", _fix_all_or_none, kinds, count=len(entries))
        return None

    def _submit(
        self, label: str, func: Callable, argument: object, count: int | None = None
    ) -> None:
        from .. import parallel

        if not self._watching:
            # Connected on first use: creating the manager starts a process pool.
            parallel.BackgroundTaskManager.instance().task_failed.connect(
                self._on_task_failed
            )
            self._watching = True
        geometry, model = self._geometry, self._model
        submitted = (model.vertices.copy(), model.triangles.copy())
        state = (_points(geometry), *submitted)
        self._set_status("Fixing")
        for button in (self._prev, self._next, self._fix, self._fix_all):
            button.setEnabled(False)
        task_id = parallel.submit_task(
            f"{label} {geometry._meta.get('name', '')}".rstrip(),
            func,
            lambda result: self._on_fixed(geometry, state, label, result, count),
            *submitted,
            argument,
            model._defects,
        )
        self._job = (task_id, geometry)
        return None

    def _on_task_failed(self, task_id: str, name: str, error: str) -> None:
        """Put the card back in use when its job died without a result."""
        if self._job is None or self._job[0] != task_id:
            return None
        geometry = self._job[1]
        self._job = None
        if self._geometry is not geometry:
            return None
        self._show_current()
        self._set_status("Could not fix", "warning")
        return None

    def _on_fixed(
        self,
        geometry: "Geometry",
        state: tuple[np.ndarray, np.ndarray, np.ndarray],
        label: str,
        result: "FixResult | None",
        count: int | None = None,
    ) -> None:
        from ..meshing.defects.check import MeshDefect
        from ..sculpt.adapter import push_topology_undo, swap_geometry_topology

        if self._job is not None and self._job[1] is geometry:
            self._job = None
        if self._geometry is not geometry:
            return None
        # Grab and smooth edit the mesh in place, so compare what was fixed.
        model = geometry.model
        current = (_points(geometry), model.vertices, model.triangles)
        if not all(np.array_equal(a, b) for a, b in zip(current, state)):
            self._show_current()
            return None
        if result is None:
            self._show_current()
            self._set_status("Could not fix", "warning")
            return None

        before = state[1:]
        swap_geometry_topology(geometry, result.vertices, result.faces)
        self._model = geometry.model
        # Construction may rewind faces; the check then no longer applies.
        if np.array_equal(self._model.triangles, result.faces):
            self._model._defects = result.defects
        push_topology_undo(
            label,
            geometry.uuid,
            before,
            (result.vertices, result.faces),
            self._resolve,
            self._on_swap,
        )
        self.mesh_replaced.emit(geometry)
        self._fade_scene()
        self._render()

        self._stop_glow()
        self.highlight.show(
            self._model.vertices,
            self._model.triangles,
            MeshDefect("fixed", result.changed),
            color=Colors.SUCCESS,
            aim=False,
            base_color=self._base_color(),
        )
        self._fixed = True
        entries = shown_defects(self._model)
        left = len(entries)
        if count is not None and entries:
            self._leftover.show(
                self._model.vertices,
                self._model.triangles,
                _together(entries),
                aim=False,
                base_color=self._base_color(),
            )
        if count is None:
            status = "Fixed" if result.outcome == "fixed" else "Improved"
        elif left == 0:
            status = "Fixed all"
        else:
            status = f"Fixed {max(count - left, 0):,}"
        self._set_status(status, "success")
        if count is not None:
            self._index = 0
            self._index_label.setText(f"{left:,} left" if left else "")
        for button in (self._prev, self._next, self._fix_all):
            button.setEnabled(left > 0)
        self._hold.start()
        self._redraw()
        return None

    def _on_swap(self, geometry: "Geometry") -> None:
        self.mesh_replaced.emit(geometry)
        self.close_if_stale()
        self._render()
        return None

    def _base_color(self) -> "tuple[float, float, float] | None":
        return self._geometry._appearance.get("base_color")

    def _fade_scene(self) -> None:
        # Fades only the actors; the stored appearance, which sessions save
        # and the restore reads, keeps the user's opacity.
        self._restore_scene()
        for geometry in self._scene():
            for actor in (geometry.actor, geometry.lod.actor):
                if actor is not None:
                    opacity = geometry._appearance.get("opacity", 1.0)
                    actor.GetProperty().SetOpacity(min(opacity, self._fade_to))
                    self._faded.append((actor, geometry))
        return None

    def _restore_scene(self) -> None:
        for actor, geometry in self._faded:
            actor.GetProperty().SetOpacity(geometry._appearance.get("opacity", 1.0))
        self._faded.clear()
        return None

    def _set_glow(self, opacity: float) -> None:
        if self._fixed:
            self.highlight.set_opacity(opacity)
            self._redraw()
        return None

    def _end_glow(self) -> None:
        if self._fixed:
            self.highlight.hide()
            self._redraw()
        return None

    def _stop_glow(self) -> None:
        self._hold.stop()
        self._fade.stop()
        self._fixed = False
        return None

    def _redraw(self) -> None:
        window = self.highlight.renderer.GetRenderWindow()
        if window is not None:
            window.Render()
        return None

    def _show_current(self) -> None:
        from ..meshing.defects.check import KINDS

        self._stop_glow()
        self._leftover.hide()
        entries = shown_defects(self._model)
        several = len(entries) > 1
        self._prev.setEnabled(several)
        self._next.setEnabled(several)
        self._fix.setEnabled(bool(entries))
        self._fix_all.setEnabled(bool(entries))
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
        self.highlight.show(
            model.vertices, model.triangles, defect, base_color=self._base_color()
        )
        self._what.setText(KINDS[defect.kind].label)
        self._index_label.setText(f"{self._index + 1} of {len(entries)}")
        self._set_status("Open")
        self._render()
        return None


def connect_defect_card(
    card: DefectCard, panes: "Sequence[DataContainerInteractor]", viewport: object
) -> Callable[[], None]:
    """Wire the card to the object lists, the viewport and sculpt.

    Parameters
    ----------
    card : DefectCard
        The card.
    panes : sequence of DataContainerInteractor
        Panes whose warning icons open the card.
    viewport : ViewportInteractor
        Viewport whose renders check the card for a replaced mesh and whose
        sculpt controller takes over meshes the card fixed.

    Returns
    -------
    callable
        Refresh for the Mesh Check menu: re-reads the card and repaints the
        lists.
    """
    lists = [pane.data_list for pane in panes]

    def mark(geometry: "Geometry | None") -> None:
        for data_list in lists:
            data_list.set_active_defect(geometry)
            data_list.tree_widget.viewport().update()
        return None

    def open_card(geometry: "Geometry") -> None:
        card.open(geometry)
        mark(geometry)
        return None

    def adopt(geometry: "Geometry") -> None:
        controller = getattr(viewport, "_sculpt_controller", None)
        if controller is not None:
            controller.adopt_topology(geometry)
        return None

    def refresh() -> None:
        card.refresh()
        mark(card.geometry)
        return None

    for data_list in lists:
        data_list.defect_requested.connect(open_card)
    card.closed.connect(lambda: mark(None))
    card.mesh_replaced.connect(adopt)
    viewport.vtk_pre_render.connect(card.close_if_stale)
    return refresh


def _together(entries: "list[MeshDefect]") -> "MeshDefect":
    """One entry covering the vertices of all ``entries``."""
    from ..meshing.defects.check import MeshDefect

    return MeshDefect("all", np.unique(np.concatenate([d.vertices for d in entries])))


def _points(geometry: "Geometry") -> np.ndarray:
    return np.array(geometry.points)


def _fix_all_or_none(
    vertices: np.ndarray, faces: np.ndarray, kinds: set[str], defects: list
) -> "FixResult | None":
    """Run Fix all in a worker, reporting to the task list."""
    from .. import parallel
    from ..meshing.defects import fix

    def progress(done: int, total: int) -> None:
        parallel.report_progress(current=done, total=total)
        return None

    try:
        return fix.fix_all(vertices, faces, defects, kinds, progress=progress)
    except Exception:
        logging.getLogger(__name__).exception("Fixing mesh defects failed")
        return None


def _fix_or_none(
    vertices: np.ndarray, faces: np.ndarray, defect: object, defects: list
) -> "FixResult | None":
    """Run the fix in a worker; a failure counts as nothing to apply."""
    from ..meshing.defects import fix

    try:
        return fix.fix_defect(vertices, faces, defect, defects)
    except Exception:
        logging.getLogger(__name__).exception("Fixing a mesh defect failed")
        return None
