import numpy as np
import open3d as o3d
import pytest
import trimesh
from qtpy.QtCore import QEvent, QPointF, Qt
from qtpy.QtGui import QMouseEvent
from qtpy.QtWidgets import QApplication

from mosaic.geometry import Geometry
from mosaic.meshing.defects.check import KINDS
from mosaic.meshing.utils import to_open3d
from mosaic.parametrization import TriangularMesh
from mosaic.settings import Settings
from mosaic.widgets import container_list
from mosaic.widgets.container_list import (
    ContainerTreeWidget,
    StyledTreeWidgetItem,
    shown_defects,
)


def _sphere(resolution=10):
    sphere = o3d.geometry.TriangleMesh.create_sphere(radius=10, resolution=resolution)
    return np.asarray(sphere.vertices), np.asarray(sphere.triangles)


def _holed_mesh():
    vs, fs = _sphere()
    return TriangularMesh(to_open3d(vs, fs[1:]), repair=False)


@pytest.fixture
def all_kinds_shown():
    before = {
        kind.setting: getattr(Settings.ui, kind.setting) for kind in KINDS.values()
    }
    for name in before:
        setattr(Settings.ui, name, True)
    yield
    for name, value in before.items():
        setattr(Settings.ui, name, value)


def _press_icon(widget, row):
    tree = widget.tree_widget
    rect = tree.visualItemRect(tree.topLevelItem(row))
    pos = QPointF(rect.left() + 16, rect.center().y())
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        tree.viewport().mapToGlobal(pos.toPoint()).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(tree.viewport(), event)


def test_point_cloud_has_no_defects(qapp, all_kinds_shown):
    geometry = Geometry(points=np.random.default_rng(0).random((20, 3)))
    assert shown_defects(geometry.model) == []


def test_holed_mesh_shows_its_hole(qapp, all_kinds_shown):
    assert [d.kind for d in shown_defects(_holed_mesh())] == ["hole"]


def test_unticked_kind_is_not_shown(qapp, all_kinds_shown):
    Settings.ui.mesh_check_holes = False
    assert shown_defects(_holed_mesh()) == []


def test_unticked_tiny_triangles_are_not_shown(qapp, all_kinds_shown):
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=10)
    vertices, faces = sphere.vertices, sphere.faces
    a, b, c = faces[0]
    point = vertices[a] + 0.03 * (vertices[b] - vertices[a])
    point += 0.01 * (vertices[c] - vertices[a])
    new_vertex = len(vertices)
    vertices = np.vstack([vertices, point])
    faces = np.vstack(
        [faces[1:], [[a, b, new_vertex], [b, c, new_vertex], [c, a, new_vertex]]]
    )
    model = TriangularMesh(to_open3d(vertices, faces), repair=False)
    assert [defect.kind for defect in shown_defects(model)] == ["tiny"]
    Settings.ui.mesh_check_tiny = False
    assert shown_defects(model) == []


def test_large_mesh_is_not_checked_while_painting(qapp, all_kinds_shown, monkeypatch):
    launched = []
    monkeypatch.setattr(container_list, "_check_in_background", launched.append)
    big = TriangularMesh(to_open3d(*_sphere(resolution=320)), repair=False)
    assert shown_defects(big) == []
    assert launched == [big] and big._defects is None


def test_pressing_the_icon_requests_the_card(qapp, all_kinds_shown):
    model = _holed_mesh()
    geometry = Geometry(points=model.vertices, model=model)
    geometry.change_representation("mesh")
    widget = ContainerTreeWidget()
    widget.resize(260, 200)
    widget.show()
    widget.tree_widget.addTopLevelItem(StyledTreeWidgetItem(geometry=geometry))
    received = []
    widget.defect_requested.connect(received.append)
    _press_icon(widget, row=0)
    assert received == [geometry]


def test_ticking_again_restores_without_rechecking(qapp, all_kinds_shown, monkeypatch):
    from mosaic import meshing
    from mosaic.gui import build_mesh_check_menu

    model = _holed_mesh()
    expected = model.defects
    monkeypatch.setattr(meshing, "check_mesh", lambda *a, **k: pytest.fail())
    menu = build_mesh_check_menu(None, refresh=lambda: None)
    holes = menu.actions()[0]
    holes.trigger()
    assert shown_defects(model) == []
    holes.trigger()
    assert shown_defects(model) == expected


def test_large_mesh_is_checked_in_a_worker_job(qapp, all_kinds_shown, monkeypatch):
    from mosaic import parallel

    submitted = []
    monkeypatch.setattr(
        parallel,
        "submit_task",
        lambda name, func, callback, *args: submitted.append((func, callback, args)),
    )
    checked = []
    container_list._defect_notifier().checked.connect(lambda: checked.append(1))
    sphere = trimesh.creation.icosphere(subdivisions=6, radius=100)
    vs, fs = np.asarray(sphere.vertices, float), np.asarray(sphere.faces)
    model = TriangularMesh(to_open3d(vs, fs[1:]), repair=False)
    assert shown_defects(model) == []
    func, callback, args = submitted.pop()
    callback(func(*args))
    assert [d.kind for d in shown_defects(model)] == ["hole"]
    assert checked == [1]


def test_too_large_mesh_is_not_checked_and_says_so(qapp, all_kinds_shown, monkeypatch):
    from mosaic import parallel

    monkeypatch.setattr(parallel, "submit_task", lambda *args, **kwargs: pytest.fail())
    notes = []
    container_list._defect_notifier().unchecked.connect(notes.append)
    model = _holed_mesh()
    assert shown_defects(model, background_faces=10, max_faces=100) == []
    assert shown_defects(model, background_faces=10, max_faces=100) == []
    assert model._defects is None
    assert len(notes) == 1
