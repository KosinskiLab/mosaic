from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import vtk

from mosaic.geometry import Geometry
from mosaic.meshing.defects.check import check_mesh
from mosaic.meshing.utils import to_open3d
from mosaic.parametrization import TriangularMesh
from mosaic.sculpt.controller import Brush, EventKind, MeshHit, SculptController
from mosaic.sculpt.erase import faces_under_brush
from mosaic.sculpt.mode import SculptInteractorStyle
from mosaic.undo import STACK
from mosaic.widgets.container_list import shown_defects

from .conftest import _grid_mesh


@pytest.fixture(autouse=True)
def _clean_stack():
    STACK.clear()
    yield
    STACK.clear()


def _sculpt(radius):
    vs, fs = _grid_mesh(n=9)
    model = TriangularMesh(to_open3d(vs, fs), repair=False)
    geometry = Geometry(points=model.vertices, model=model)
    controller = SculptController(Brush(radius=radius))
    controller.attach_geometry(geometry)
    controller.set_tool("erase")
    return controller, geometry


def _stroke(controller, point, face=-1):
    controller._pick = MagicMock(
        return_value=MeshHit(
            world_position=np.asarray(point, float),
            normal=np.array([0.0, 0.0, 1.0]),
            face=face,
        )
    )
    controller.handle_event(EventKind.LMB_DOWN, 5, 5)
    controller.handle_event(EventKind.MOUSE_MOVE, 6, 6)
    controller.handle_event(EventKind.LMB_UP, 6, 6)


def test_brush_covers_the_triangles_whose_centres_it_holds():
    vs, fs = _grid_mesh(n=9)
    centre = np.array([0.5, 0.5, 0.0])
    inside = np.linalg.norm(vs[fs].mean(axis=1) - centre, axis=1) <= 0.2
    found = faces_under_brush(vs[fs].mean(axis=1), centre, 0.2, face=-1)
    np.testing.assert_array_equal(found, inside)


def _triangles(vs, fs):
    return {frozenset(map(tuple, np.round(vs[f], 6).tolist())) for f in fs}


def test_small_brush_selects_the_triangle_under_the_cursor():
    controller, geometry = _sculpt(radius=1e-4)
    vs, fs = geometry.model.vertices.copy(), geometry.model.triangles.copy()
    _stroke(controller, vs[fs[17]].mean(axis=0), face=17)
    controller.commit_erase()
    removed = _triangles(vs, fs) - _triangles(
        geometry.model.vertices, geometry.model.triangles
    )
    assert removed == _triangles(vs, fs[[17]])


def test_selection_leaves_the_mesh_colours_alone():
    controller, geometry = _sculpt(radius=0.2)
    _stroke(controller, [0.5, 0.5, 0.0])
    assert not controller._tint_active


def test_erase_strokes_build_a_selection_until_commit():
    single, _ = _sculpt(radius=0.2)
    _stroke(single, [0.25, 0.25, 0.0])
    single.commit_erase()
    one_stroke = len(single._geometry.model.triangles)
    STACK.clear()

    controller, geometry = _sculpt(radius=0.2)
    vertices = geometry.model.vertices.copy()
    triangles = geometry.model.triangles.copy()
    _stroke(controller, [0.25, 0.25, 0.0])
    _stroke(controller, [0.75, 0.75, 0.0])
    assert len(geometry.model.triangles) == len(triangles)
    controller.commit_erase()
    assert len(geometry.model.triangles) < one_stroke < len(triangles)
    STACK.undo()
    np.testing.assert_array_equal(geometry.model.vertices, vertices)
    np.testing.assert_array_equal(geometry.model.triangles, triangles)


def test_switching_tool_drops_the_erase_selection():
    controller, geometry = _sculpt(radius=0.2)
    count = len(geometry.model.triangles)
    _stroke(controller, [0.5, 0.5, 0.0])
    controller.set_tool("smooth")
    controller.set_tool("erase")
    controller.commit_erase()
    assert len(geometry.model.triangles) == count


def test_commit_erase_reports_the_topology_change():
    controller, _ = _sculpt(radius=0.2)
    changes = []
    controller.bind_renderer(
        vtk.vtkRenderer(), topology_callback=lambda: changes.append(1)
    )
    controller.set_tool("erase")
    _stroke(controller, [0.5, 0.5, 0.0])
    controller.commit_erase()
    assert changes == [1]


def test_delete_in_erase_removes_faces_not_objects():
    from mosaic.gui import App

    controller, geometry = _sculpt(radius=0.2)
    count = len(geometry.model.triangles)
    _stroke(controller, [0.5, 0.5, 0.0])
    style = SimpleNamespace(controller=controller)
    style.remove_selected = lambda: SculptInteractorStyle.remove_selected(style)
    app = SimpleNamespace(
        interactor=SimpleNamespace(GetInteractorStyle=lambda: style), cdata=Mock()
    )
    App.remove_selected(app)
    assert len(geometry.model.triangles) < count
    app.cdata.models.remove_selection.assert_not_called()


def test_erasing_every_face_leaves_an_empty_mesh(qapp):
    controller, geometry = _sculpt(radius=5.0)
    _stroke(controller, [0.5, 0.5, 0.0])
    controller.commit_erase()
    assert len(geometry.model.triangles) == 0
    assert check_mesh(geometry.model.vertices, geometry.model.triangles) == []
    assert shown_defects(geometry.model) == []


def test_hover_shows_the_triangles_a_click_would_select():
    from vtkmodules.util import numpy_support

    controller, geometry = _sculpt(radius=0.2)
    controller.bind_renderer(vtk.vtkRenderer())
    controller.bind_mesh_actor(vtk.vtkActor())
    controller.set_tool("erase")
    vs, fs = geometry.model.vertices, geometry.model.triangles
    for face in (17, 40):
        point = vs[fs[face]].mean(axis=0) + [0.03, 0.01, 0.0]
        controller._pick = MagicMock(
            return_value=MeshHit(
                world_position=point, normal=np.array([0.0, 0.0, 1.0]), face=face
            )
        )
        controller.handle_event(EventKind.MOUSE_MOVE, 5, 5)
        polys = controller._erase_hover._actor.GetMapper().GetInput().GetPolys()
        shown = numpy_support.vtk_to_numpy(polys.GetConnectivityArray()).reshape(-1, 3)
        selected = faces_under_brush(vs[fs].mean(axis=1), point, 0.2, face)
        assert {tuple(sorted(r)) for r in shown.tolist()} == {
            tuple(sorted(r)) for r in fs[selected].tolist()
        }


def test_hover_does_not_build_the_connect_lookups(monkeypatch):
    from mosaic.sculpt import session

    def refuse(*args, **kwargs):
        raise AssertionError

    monkeypatch.setattr(session, "ConnectIndex", refuse)
    controller, geometry = _sculpt(radius=0.2)
    controller.bind_renderer(vtk.vtkRenderer())
    controller.bind_mesh_actor(vtk.vtkActor())
    controller.set_tool("erase")
    vs, fs = geometry.model.vertices, geometry.model.triangles
    controller._pick = MagicMock(
        return_value=MeshHit(
            world_position=vs[fs[17]].mean(axis=0),
            normal=np.array([0.0, 0.0, 1.0]),
            face=17,
        )
    )
    controller.handle_event(EventKind.MOUSE_MOVE, 5, 5)
    assert controller._erase_hover._actor is not None
