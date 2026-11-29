import numpy as np
import pytest
import vtk
from operations.test_mesh_check import _icosphere, _split_sliver
from qtpy.QtCore import QEvent, QObject, Signal

from mosaic.geometry import Geometry
from mosaic.meshing.defects.check import KINDS
from mosaic.meshing.utils import to_open3d
from mosaic.parametrization import TriangularMesh
from mosaic.settings import Settings
from mosaic.widgets.defect_card import DefectCard
from mosaic.widgets.defect_highlight import DefectHighlight


def _geometry(vs, fs):
    model = TriangularMesh(to_open3d(vs, fs), repair=False)
    return Geometry(points=model.vertices, model=model, meta={"name": "Cluster 10"})


def _holed():
    vs, fs = _icosphere()
    return vs, fs[~np.isin(fs, 0).any(axis=1)]


def _two_entries():
    vs, fs = _holed()
    far = int(np.argmin(vs[fs].mean(axis=1)[:, 2]))
    return _geometry(*_split_sliver(vs, fs, far))


@pytest.fixture
def shown_kinds():
    names = [kind.setting for kind in KINDS.values()]
    before = {name: getattr(Settings.ui, name) for name in names}
    for name in names:
        setattr(Settings.ui, name, True)
    yield
    for name, value in before.items():
        setattr(Settings.ui, name, value)


def _card(geometries):
    by_uuid = {g.uuid: g for g in geometries}
    highlight = DefectHighlight(vtk.vtkRenderer())
    return DefectCard(None, highlight, lambda: None, by_uuid.get), by_uuid


def test_open_shows_the_first_entry(qapp, shown_kinds):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    assert card.index == 0
    assert card.status == "Open"
    assert card.label == "Tiny triangles"


def test_step_wraps_around(qapp, shown_kinds):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    card.step(-1)
    assert card.index == 1
    assert card.label == "Hole"


def test_one_entry_disables_the_arrows(qapp, shown_kinds):
    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    assert not card._prev.isEnabled() and not card._next.isEnabled()


def test_card_keeps_its_size_across_entries(qapp, shown_kinds):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    sizes = set()
    for _ in range(3):
        sizes.add((card.sizeHint().width(), card.sizeHint().height()))
        card.step(1)
    assert len(sizes) == 1 and sizes.pop()[0] == 180


def test_replaced_mesh_closes_the_card(qapp, shown_kinds):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    other = TriangularMesh(to_open3d(*_icosphere()), repair=False)
    geometry.swap_data(points=other.vertices, faces=other.triangles, model=other)
    card.close_if_stale()
    assert card.geometry is None
    assert card.highlight.defect is None


def test_removed_mesh_closes_the_card(qapp, shown_kinds):
    geometry = _two_entries()
    card, by_uuid = _card([geometry])
    card.open(geometry)
    by_uuid.clear()
    card.close_if_stale()
    assert card.geometry is None
    assert card.highlight.defect is None


def test_unticking_the_shown_kind_moves_on(qapp, shown_kinds):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    Settings.ui.mesh_check_tiny = False
    card.refresh()
    assert card.index == 0
    assert card.label == "Hole"


class _Manager(QObject):
    task_failed = Signal(str, str, str)


class _Held(list):
    manager = None
    last_id = None


@pytest.fixture
def inline_tasks(monkeypatch):
    import itertools

    from mosaic import parallel
    from mosaic.undo import STACK

    held = _Held()
    ids = itertools.count()
    manager = _Manager()
    held.manager = manager
    monkeypatch.setattr(
        parallel.BackgroundTaskManager, "instance", classmethod(lambda cls: manager)
    )

    def submit(name, func, callback, *args, **kwargs):
        held.append(lambda: callback(func(*args, **kwargs)))
        held.last_id = f"task-{next(ids)}"
        return held.last_id

    monkeypatch.setattr(parallel, "submit_task", submit)
    STACK.clear()
    yield held
    STACK.clear()


def _fix(card, held):
    card.fix()
    held.pop()()


def test_fix_replaces_the_mesh_and_reports_fixed(qapp, shown_kinds, inline_tasks):
    from mosaic.widgets.container_list import shown_defects

    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    _fix(card, inline_tasks)
    assert card.status == "Fixed"
    assert shown_defects(geometry.model) == []


def test_fix_is_one_undo_step_that_restores_the_mesh(qapp, shown_kinds, inline_tasks):
    from mosaic.undo import STACK

    geometry = _geometry(*_holed())
    vertices = geometry.model.vertices.copy()
    triangles = geometry.model.triangles.copy()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix(card, inline_tasks)
    STACK.undo()
    np.testing.assert_array_equal(geometry.model.vertices, vertices)
    np.testing.assert_array_equal(geometry.model.triangles, triangles)
    assert card.geometry is None


def test_late_result_for_a_changed_mesh_is_dropped(qapp, shown_kinds, inline_tasks):
    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix()
    replacement = TriangularMesh(to_open3d(*_icosphere()), repair=False)
    geometry.swap_data(
        points=replacement.vertices, faces=replacement.triangles, model=replacement
    )
    inline_tasks.pop()()
    assert geometry.model is replacement


def test_could_not_fix_leaves_the_mesh(qapp, shown_kinds, inline_tasks, monkeypatch):
    from mosaic.meshing.defects import fix

    monkeypatch.setattr(fix, "fix_defect", lambda *args, **kwargs: None)
    geometry = _geometry(*_holed())
    model = geometry.model
    card, _ = _card([geometry])
    card.open(geometry)
    _fix(card, inline_tasks)
    assert card.status == "Could not fix"
    assert geometry.model is model


def test_failed_job_makes_the_card_usable_again(qapp, shown_kinds, inline_tasks):
    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix()
    assert card.status == "Fixing"
    inline_tasks.manager.task_failed.emit(inline_tasks.last_id, "Fix Hole", "died")
    assert card.status != "Fixing"
    assert card._fix.isEnabled()


def test_failure_of_another_task_leaves_a_running_fix(qapp, shown_kinds, inline_tasks):
    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix()
    inline_tasks.manager.task_failed.emit("other-task", "Other", "died")
    assert card.status == "Fixing"
    assert not card._fix.isEnabled()


def test_late_result_of_an_old_job_keeps_watching_the_new_one(
    qapp, shown_kinds, inline_tasks
):
    first, second = _geometry(*_holed()), _geometry(*_holed())
    card, _ = _card([first, second])
    card.open(first)
    card.fix()
    late = inline_tasks.pop()
    card.open(second)
    card.fix()
    late()
    inline_tasks.manager.task_failed.emit(inline_tasks.last_id, "Fix Hole", "died")
    assert card.status != "Fixing"


def test_glow_fades_and_hides(qapp, shown_kinds, inline_tasks):
    from qtpy.QtTest import QTest

    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    card._hold.setInterval(1)
    card._fade.setDuration(1)
    _fix(card, inline_tasks)
    assert card.highlight.defect is not None
    QTest.qWait(300)
    assert card.highlight.defect is None
    assert card.geometry is geometry


class _Viewport(QObject):
    vtk_pre_render = Signal()

    def __init__(self, panes):
        super().__init__()
        self.panes = panes
        self._sculpt_controller = None

    def render(self, **kwargs):
        for pane in self.panes:
            pane.data_list.update(pane._uuid_to_items())


def _wired(geometry):
    from unittest.mock import Mock

    from mosaic.commands.session import Session
    from mosaic.interactor import DataContainerInteractor
    from mosaic.widgets.defect_card import connect_defect_card

    pane = DataContainerInteractor(Session(quiet=True), role="models")
    viewport = _Viewport([pane])
    pane.attach_viewport(Mock(render=viewport.render))
    pane.add(geometry)
    geometry = pane.container.data[0]
    pane.render()
    highlight = DefectHighlight(vtk.vtkRenderer())
    card = DefectCard(None, highlight, viewport.render, pane.container.get)
    refresh = connect_defect_card(card, [pane], viewport)
    return card, pane, viewport, geometry, refresh


def test_sculpt_keeps_its_tool_and_strokes_the_fixed_mesh(
    qapp, shown_kinds, inline_tasks
):
    from unittest.mock import MagicMock

    from mosaic.sculpt.controller import (
        Brush,
        EventKind,
        MeshHit,
        SculptController,
    )

    card, pane, viewport, geometry, _ = _wired(_geometry(*_holed()))
    controller = SculptController(Brush(radius=6.0))
    controller.attach_geometry(geometry)
    controller.set_tool("smooth")
    viewport._sculpt_controller = controller
    card.open(geometry)
    _fix(card, inline_tasks)
    target = controller.session.target
    assert controller.session.tool == "smooth"
    np.testing.assert_array_equal(target.fs, geometry.model.triangles)

    before = target.vs.copy()
    point = before[target.fs[0]].mean(axis=0)
    controller._pick = MagicMock(
        return_value=MeshHit(world_position=point, normal=point / np.linalg.norm(point))
    )
    controller.handle_event(EventKind.LMB_DOWN, 5, 5)
    controller.handle_event(EventKind.MOUSE_MOVE, 6, 6)
    controller.handle_event(EventKind.LMB_UP, 6, 6)
    assert not np.allclose(controller.session.target.vs, before)


def test_fix_repaints_the_list(qapp, shown_kinds, inline_tasks):
    card, pane, viewport, geometry, _ = _wired(_geometry(*_holed()))
    pane.data_list.resize(260, 200)
    pane.data_list.show()
    card.open(geometry)
    qapp.processEvents()

    class Paints(QObject):
        count = 0

        def eventFilter(self, obj, event):
            self.count += event.type() == QEvent.Type.Paint
            return False

    paints = Paints()
    pane.data_list.tree_widget.viewport().installEventFilter(paints)
    _fix(card, inline_tasks)
    qapp.processEvents()
    assert paints.count > 0


def test_late_result_keeps_a_stroke_made_while_fixing(qapp, shown_kinds, inline_tasks):
    from mosaic.sculpt.adapter import PolyDataPointWriter, sync_model_vertices

    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    model = geometry.model
    card.fix()
    stroked = np.asarray(geometry.points, dtype=np.float64).copy()
    stroked[0] += 0.5
    PolyDataPointWriter(geometry._data).write(stroked)
    sync_model_vertices(geometry, stroked)
    inline_tasks.pop()()
    assert geometry.model is model
    np.testing.assert_allclose(geometry.model.vertices[0], stroked[0])


def test_failing_fix_reports_could_not_fix(
    qapp, shown_kinds, inline_tasks, monkeypatch
):
    from mosaic.meshing.defects import fix

    def broken(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(fix, "fix_defect", broken)
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix(card, inline_tasks)
    assert card.status == "Could not fix"
    assert card._fix.isEnabled() and card._next.isEnabled()


def test_card_fades_the_scene_and_restores_it(qapp, shown_kinds):
    geometry = _geometry(*_holed())
    other = _geometry(*_icosphere())
    other.set_appearance(opacity=0.7)
    by_uuid = {g.uuid: g for g in (geometry, other)}
    card = DefectCard(
        None,
        DefectHighlight(vtk.vtkRenderer()),
        lambda: None,
        by_uuid.get,
        scene=lambda: list(by_uuid.values()),
    )
    card.open(geometry)
    assert geometry.actor.GetProperty().GetOpacity() < 0.5
    assert other.actor.GetProperty().GetOpacity() < 0.5
    other.set_appearance(opacity=0.6)
    card.close_card()
    assert geometry.actor.GetProperty().GetOpacity() == 1.0
    assert other.actor.GetProperty().GetOpacity() == 0.6


def test_fix_does_not_check_the_whole_mesh_again(
    qapp, shown_kinds, inline_tasks, monkeypatch
):
    from mosaic.meshing.defects import fix

    monkeypatch.setattr(fix, "check_mesh", lambda *args, **kwargs: pytest.fail())
    geometry = _geometry(*_holed())
    card, _ = _card([geometry])
    card.open(geometry)
    _fix(card, inline_tasks)
    assert card.status == "Fixed"


def _fix_all(card, held):
    card.fix_all()
    held.pop()()


def test_fix_all_fixes_every_shown_entry(qapp, shown_kinds, inline_tasks):
    from mosaic.widgets.container_list import shown_defects

    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    assert len(shown_defects(geometry.model)) == 2
    _fix_all(card, inline_tasks)
    assert shown_defects(geometry.model) == []
    assert card.status == "Fixed all"


def test_fix_all_leaves_unshown_kinds(qapp, shown_kinds, inline_tasks):
    from mosaic.widgets.container_list import shown_defects

    Settings.ui.mesh_check_tiny = False
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix_all(card, inline_tasks)
    Settings.ui.mesh_check_tiny = True
    assert [d.kind for d in shown_defects(geometry.model)] == ["tiny"]


def test_fix_all_is_one_undo_step(qapp, shown_kinds, inline_tasks):
    from mosaic.undo import STACK

    geometry = _two_entries()
    vertices = geometry.model.vertices.copy()
    triangles = geometry.model.triangles.copy()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix_all(card, inline_tasks)
    STACK.undo()
    np.testing.assert_array_equal(geometry.model.vertices, vertices)
    np.testing.assert_array_equal(geometry.model.triangles, triangles)


def test_buttons_wait_while_fix_all_runs(qapp, shown_kinds, inline_tasks):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix_all()
    assert not any(
        b.isEnabled() for b in (card._prev, card._next, card._fix, card._fix_all)
    )
    inline_tasks.pop()()
    assert card._prev.isEnabled() is False and card._fix_all.isEnabled() is False


def _vertices(entries):
    return np.unique(np.concatenate([d.vertices for d in entries]))


def test_fix_all_lights_every_shown_entry_while_running(
    qapp, shown_kinds, inline_tasks
):
    from mosaic.widgets.container_list import shown_defects

    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix_all()
    np.testing.assert_array_equal(
        np.unique(card.highlight.defect.vertices),
        _vertices(shown_defects(geometry.model)),
    )


def test_fix_all_frames_the_whole_object(qapp, shown_kinds, inline_tasks):
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    card.fix_all()
    vertices = geometry.model.vertices
    camera = card.highlight.renderer.GetActiveCamera()
    centre = (vertices.min(axis=0) + vertices.max(axis=0)) / 2
    np.testing.assert_allclose(camera.GetFocalPoint(), centre)
    distance = np.linalg.norm(np.subtract(camera.GetPosition(), centre))
    assert distance > np.ptp(vertices, axis=0).max()


def _fix_one_of_all(monkeypatch):
    from mosaic.meshing.defects import fix

    monkeypatch.setattr(
        fix,
        "fix_all",
        lambda vs, fs, defects, kinds, progress=None: fix.fix_defect(
            vs, fs, defects[0], defects
        ),
    )


def test_fix_all_shows_leftovers_next_to_the_fixed_glow(
    qapp, shown_kinds, inline_tasks, monkeypatch
):
    from mosaic.widgets.container_list import shown_defects

    _fix_one_of_all(monkeypatch)
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix_all(card, inline_tasks)
    left = shown_defects(geometry.model)
    assert len(left) == 1
    assert card.highlight.defect.kind == "fixed"
    np.testing.assert_array_equal(
        np.unique(card._leftover.defect.vertices), _vertices(left)
    )


def test_stepping_after_fix_all_returns_to_one_entry(
    qapp, shown_kinds, inline_tasks, monkeypatch
):
    _fix_one_of_all(monkeypatch)
    geometry = _two_entries()
    card, _ = _card([geometry])
    card.open(geometry)
    _fix_all(card, inline_tasks)
    card.step(1)
    assert card._leftover.defect is None
    assert card.highlight.defect.kind != "fixed"
