import numpy as np
import pytest
import vtk
from operations.test_mesh_check import _icosphere, _split_sliver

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


@pytest.fixture
def inline_tasks(monkeypatch):
    from mosaic import parallel
    from mosaic.undo import STACK

    held = []
    monkeypatch.setattr(
        parallel,
        "submit_task",
        lambda name, func, callback, *args, **kwargs: held.append(
            lambda: callback(func(*args, **kwargs))
        ),
    )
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
