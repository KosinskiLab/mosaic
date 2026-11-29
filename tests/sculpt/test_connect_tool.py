from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import vtk
from qtpy.QtCore import QEvent, Qt
from qtpy.QtGui import QAction, QKeyEvent, QKeySequence
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QMainWindow, QWidget
from vtkmodules.util import numpy_support

from mosaic.geometry import Geometry
from mosaic.meshing.utils import _orientation_conflicts, to_open3d
from mosaic.parametrization import TriangularMesh
from mosaic.sculpt.connect import boundary_edges
from mosaic.sculpt.controller import EventKind, MeshHit, SculptController
from mosaic.sculpt.mode import SculptInteractorStyle
from mosaic.sculpt.shortcuts import SculptShortcutFilter
from mosaic.sculpt.tools import patch_touched_loops
from mosaic.undo import STACK

from .test_connect import grid, opposite_pieces, two_patches


@pytest.fixture(autouse=True)
def _clean_stack():
    STACK.clear()
    yield
    STACK.clear()


def _geometry(vertices, faces):
    model = TriangularMesh(to_open3d(vertices, faces), repair=False)
    return Geometry(points=model.vertices, model=model)


def _connect(vertices=None, faces=None, status=None):
    if vertices is None:
        vertices, faces = two_patches()
    geometry = _geometry(vertices, faces)
    renderer = vtk.vtkRenderer()
    controller = SculptController()
    controller.attach_geometry(geometry)
    controller.bind_renderer(renderer, status_callback=status)
    controller.bind_mesh_actor(vtk.vtkActor())
    base = renderer.GetActors().GetNumberOfItems()
    controller.set_tool("connect")
    return controller, geometry, renderer, base


def _aim(controller, vertex):
    target = controller.session.target
    face = int(np.flatnonzero((target.fs == vertex).any(axis=1))[0])
    controller._pick = MagicMock(
        return_value=MeshHit(
            world_position=target.vs[vertex].copy(),
            normal=np.array([0.0, 0.0, 1.0]),
            face=face,
        )
    )
    controller.handle_event(EventKind.MOUSE_MOVE, 5, 5)
    return None


def _click(controller, *vertices):
    for vertex in vertices:
        _aim(controller, vertex)
        controller.handle_event(EventKind.LMB_DOWN, 5, 5)
        controller.handle_event(EventKind.LMB_UP, 5, 5)
    return None


def _faces(controller):
    return controller.session.target.fs.copy()


def _key(key, kind=QEvent.Type.KeyPress):
    return QKeyEvent(kind, int(key), Qt.KeyboardModifier.NoModifier)


def _style(controller, status=None, deselect=None):
    window = vtk.vtkRenderWindow()
    window.SetSize(200, 200)
    window.AddRenderer(controller._renderer)
    widget = SimpleNamespace(GetRenderWindow=lambda: window)
    style = SculptInteractorStyle(
        widget, Mock(), controller, status=status, deselect=deselect
    )
    interactor = vtk.vtkGenericRenderWindowInteractor()
    interactor.SetRenderWindow(window)
    interactor.EnableRenderOff()
    interactor.SetInteractorStyle(style)
    style.SetDefaultRenderer(controller._renderer)
    style._bound_actor = controller._mesh_actor
    return interactor, style


def test_three_clicks_add_one_triangle_as_one_undo_step():
    controller, geometry, _, _ = _connect()
    count = len(geometry.model.triangles)
    _click(controller, 6, 9, 7)
    assert len(geometry.model.triangles) == count + 1
    assert set(geometry.model.triangles[-1].tolist()) == {6, 7, 9}
    assert STACK.undo() is not None
    assert STACK.undo() is None


def test_a_fourth_click_continues_the_strip():
    controller, geometry, _, _ = _connect()
    count = len(geometry.model.triangles)
    _click(controller, 6, 9, 7, 10)
    faces = geometry.model.triangles
    assert len(faces) == count + 2
    assert set(faces[-1].tolist()) == {9, 7, 10}
    assert {9, 7} <= set(faces[-2].tolist())


def test_refused_triangle_changes_nothing():
    controller, _, _, _ = _connect()
    _click(controller, 6, 9, 7)
    faces = _faces(controller)
    picks = controller.connect_picks
    _click(controller, 6)
    assert np.array_equal(_faces(controller), faces)
    assert controller.connect_picks == picks
    assert STACK.undo() is not None
    assert STACK.undo() is None


def test_connect_then_patch_fills_the_merged_loop():
    controller, _, _, _ = _connect()
    _click(controller, 6, 9, 7, 10)
    target = controller.session.target
    loop = np.unique(boundary_edges(target.fs))
    result = patch_touched_loops(target.vs, target.fs, loop)
    assert result is not None
    assert len(boundary_edges(result[1])) == 0


def test_undo_clears_picks_and_restores_each_triangle():
    controller, geometry, _, _ = _connect()
    original = _faces(controller)
    _click(controller, 6, 9, 7)
    first = _faces(controller)
    _click(controller, 10)
    STACK.undo()
    assert controller.connect_picks == ()
    assert np.array_equal(_faces(controller), first)
    STACK.undo()
    assert np.array_equal(_faces(controller), original)
    assert np.array_equal(geometry.model.triangles, original)


def test_escape_clears_picks_first():
    controller, _, _, _ = _connect()
    shortcuts = SculptShortcutFilter(controller)
    _click(controller, 6, 9)
    assert shortcuts.eventFilter(None, _key(Qt.Key.Key_Escape)) is True
    assert controller.connect_picks == ()
    assert shortcuts.eventFilter(None, _key(Qt.Key.Key_Escape)) is False


def test_escape_with_picks_does_not_reach_the_viewing_shortcut(qtbot):
    controller, _, _, _ = _connect()
    window = QMainWindow()
    qtbot.addWidget(window)
    view = QWidget()
    view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    window.setCentralWidget(view)
    fired = []
    action = QAction(window)
    action.setShortcut(QKeySequence(Qt.Key.Key_Escape))
    action.triggered.connect(lambda: fired.append(True))
    window.addAction(action)
    shortcuts = SculptShortcutFilter(controller)
    view.installEventFilter(shortcuts)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    view.setFocus()
    _click(controller, 6)
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert controller.connect_picks == ()
    assert fired == []
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert fired == [True]


def test_right_click_without_drag_clears_picks():
    controller, _, _, _ = _connect()
    interactor, _ = _style(controller)
    _click(controller, 6, 9)
    interactor.SetEventInformation(100, 100, 0, 0)
    interactor.InvokeEvent("RightButtonPressEvent")
    interactor.SetEventInformation(140, 120, 0, 0)
    interactor.InvokeEvent("MouseMoveEvent")
    interactor.InvokeEvent("RightButtonReleaseEvent")
    assert controller.connect_picks == (6, 9)
    interactor.SetEventInformation(100, 100, 0, 0)
    interactor.InvokeEvent("RightButtonPressEvent")
    interactor.SetEventInformation(102, 101, 0, 0)
    interactor.InvokeEvent("RightButtonReleaseEvent")
    assert controller.connect_picks == ()


def test_tool_change_clears_picks():
    controller, _, renderer, base = _connect()
    _click(controller, 6, 9)
    assert renderer.GetActors().GetNumberOfItems() > base
    controller.set_tool("smooth")
    assert controller.connect_picks == ()
    assert renderer.GetActors().GetNumberOfItems() == base


def test_binding_another_mesh_clears_picks():
    controller, _, renderer, base = _connect()
    _click(controller, 6, 9)
    controller.attach_geometry(_geometry(*grid(3)))
    assert controller.connect_picks == ()
    assert renderer.GetActors().GetNumberOfItems() == base


def test_click_on_another_mesh_hints_and_keeps_the_binding():
    controller, geometry, _, _ = _connect()
    status = Mock()
    interactor, style = _style(controller, status=status)
    other = _geometry(*grid(3))
    style._pick_mesh_geometry_at = Mock(return_value=(other, vtk.vtkActor()))
    _click(controller, 6, 9)
    faces = _faces(controller)
    interactor.SetEventInformation(50, 50, 0, 0)
    interactor.InvokeEvent("MouseMoveEvent")
    interactor.InvokeEvent("LeftButtonPressEvent")
    interactor.InvokeEvent("LeftButtonReleaseEvent")
    status.assert_called_once()
    assert controller._geometry is geometry
    assert controller.connect_picks == (6, 9)
    assert np.array_equal(_faces(controller), faces)


def _ghost(renderer):
    for actor in renderer.GetActors():
        polys = actor.GetMapper().GetInput().GetPolys()
        if polys.GetNumberOfCells():
            return set(
                numpy_support.vtk_to_numpy(polys.GetConnectivityArray()).tolist()
            )
    return set()


def _line_actors(renderer):
    return [
        a
        for a in renderer.GetActors()
        if a.GetMapper().GetInput().GetNumberOfLines() > 0
    ]


def test_strip_pivots_when_the_last_edge_is_closed():
    v1, f1 = grid(4)
    v2, f2 = grid(4, x0=5.0)
    controller, geometry, _, _ = _connect(
        np.vstack([v1, v2]), np.vstack([f1, f2 + len(v1)])
    )
    count = len(geometry.model.triangles)
    _click(controller, 12, 16, 13, 14, 17)
    faces = geometry.model.triangles
    assert len(faces) == count + 3
    assert set(faces[-1].tolist()) == {16, 14, 17}


def test_strip_grows_on_the_side_nearest_the_cursor():
    v1, f1 = grid(4)
    v2, f2 = grid(4, x0=5.0)
    controller, geometry, renderer, _ = _connect(
        np.vstack([v1, v2]), np.vstack([f1, f2 + len(v1)])
    )
    _click(controller, 13, 17, 12)
    _aim(controller, 14)
    assert _ghost(renderer) == {13, 17, 14}
    _click(controller, 14)
    assert set(geometry.model.triangles[-1].tolist()) == {13, 17, 14}


def test_strip_ends_when_no_edge_is_left_open():
    vertices, faces = grid(4)
    hole = next(i for i, f in enumerate(faces) if set(f) == {5, 9, 10})
    controller, geometry, _, _ = _connect(vertices, np.delete(faces, hole, axis=0))
    _click(controller, 5, 9, 10)
    assert len(geometry.model.triangles) == len(faces)
    assert controller.connect_picks == ()


def test_bridging_opposite_pieces_flips_one_in_the_same_undo_step():
    vertices, faces, _, _ = opposite_pieces(4)
    faces = faces[np.arange(len(faces)) != 8]
    status = Mock()
    controller, geometry, _, _ = _connect(vertices, faces, status=status)
    original = _faces(controller)
    _click(controller, 6, 9, 7)
    first = _faces(controller)
    status.reset_mock()
    _click(controller, 10)
    joined = _faces(controller)
    assert len(joined) == len(first) + 1
    assert _orientation_conflicts(joined) == 0
    assert status.call_count == 1
    assert np.array_equal(geometry.model.triangles, joined)
    STACK.undo()
    assert np.array_equal(_faces(controller), first)
    STACK.redo()
    assert np.array_equal(_faces(controller), joined)
    STACK.undo()
    STACK.undo()
    assert np.array_equal(_faces(controller), original)


def _arrays(value, seen):
    if id(value) in seen:
        return []
    seen.add(id(value))
    if isinstance(value, np.ndarray):
        return [value]
    found = []
    for cell in getattr(value, "__closure__", None) or ():
        found += _arrays(cell.cell_contents, seen)
    for item in (*getattr(value, "args", ()), *getattr(value, "keywords", {}).values()):
        found += _arrays(item, seen)
    if isinstance(value, (tuple, list)):
        for item in value:
            found += _arrays(item, seen)
    return found


def test_undo_entries_hold_only_the_added_triangles():
    controller, _, _, _ = _connect()
    _click(controller, 6, 9, 7, 10, 8)
    entries = list(STACK._undo)
    assert len(entries) == 3
    for entry in entries:
        arrays = _arrays(entry.undo, set()) + _arrays(entry.redo, set())
        assert arrays and max(a.size for a in arrays) <= 3


def test_undo_and_redo_of_a_strip_restore_each_face_set():
    controller, _, _, _ = _connect()
    steps = [_faces(controller)]
    for vertex in (6, 9, 7, 10, 8):
        _click(controller, vertex)
        if len(_faces(controller)) > len(steps[-1]):
            steps.append(_faces(controller))
    assert len(steps) == 4
    for expected in steps[-2::-1]:
        STACK.undo()
        assert np.array_equal(_faces(controller), expected)
    for expected in steps[1:]:
        STACK.redo()
        assert np.array_equal(_faces(controller), expected)


def test_boundary_stays_drawn_after_clearing_or_undoing():
    controller, _, renderer, _ = _connect()
    assert _line_actors(renderer)
    _click(controller, 6, 9)
    controller.clear_connect_picks()
    assert _line_actors(renderer)
    _click(controller, 6, 9, 7)
    STACK.undo()
    assert _line_actors(renderer)
    STACK.redo()
    assert _line_actors(renderer)


def test_first_pick_hints_once():
    status = Mock()
    controller, _, _, _ = _connect(status=status)
    _click(controller, 6)
    controller.clear_connect_picks()
    _click(controller, 9, 10)
    assert status.call_count == 1


def test_refused_click_reports_why():
    status = Mock()
    controller, _, _, _ = _connect(status=status)
    _click(controller, 6, 9, 7)
    status.reset_mock()
    faces = _faces(controller)
    _click(controller, 6)
    assert np.array_equal(_faces(controller), faces)
    assert status.call_count == 1


def test_brackets_leave_the_radius_alone_in_connect():
    controller, _, _, _ = _connect()
    radius = controller.brush.radius
    controller.handle_hotkey("[")
    assert controller.brush.radius == radius
    controller.handle_hotkey("]")
    assert controller.brush.radius == radius
    controller.set_tool("erase")
    controller.handle_hotkey("[")
    assert controller.brush.radius < radius


def _right_click(interactor, drag=0):
    interactor.SetEventInformation(100, 100, 0, 0)
    interactor.InvokeEvent("RightButtonPressEvent")
    interactor.SetEventInformation(100 + drag, 100, 0, 0)
    interactor.InvokeEvent("MouseMoveEvent")
    interactor.InvokeEvent("RightButtonReleaseEvent")
    return None


def test_right_click_deselects_without_picks():
    controller, _, _, _ = _connect()
    deselect = Mock()
    interactor, _ = _style(controller, deselect=deselect)
    _right_click(interactor, drag=40)
    deselect.assert_not_called()
    _right_click(interactor)
    deselect.assert_called_once()


def test_right_click_clears_picks_before_deselecting():
    controller, _, _, _ = _connect()
    deselect = Mock()
    interactor, _ = _style(controller, deselect=deselect)
    _click(controller, 6, 9)
    _right_click(interactor)
    assert controller.connect_picks == ()
    deselect.assert_not_called()
    _right_click(interactor)
    deselect.assert_called_once()
