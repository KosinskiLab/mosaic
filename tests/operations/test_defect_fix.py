import igl
import numpy as np

from mosaic.meshing.defects import fix
from mosaic.meshing.defects.check import check_mesh
from mosaic.meshing.defects.fix import fix_defect

from .test_mesh_check import (
    _crease,
    _fold_overs,
    _icosphere,
    _split_sliver,
    _twisted_rim,
)


def _holed():
    vs, fs = _icosphere()
    return vs, fs[~np.isin(fs, 0).any(axis=1)]


def _rows(faces):
    return {tuple(row) for row in np.sort(faces, axis=1).tolist()}


def test_fix_removes_a_twisted_area_and_its_hole():
    vs, fs, _ = _twisted_rim()
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    assert result.outcome == "fixed"
    assert check_mesh(result.vertices, result.faces) == []


def test_fix_fills_a_clean_hole_without_cutting():
    vs, fs = _holed()
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    kept = np.unique(fs)
    remap = np.full(len(vs), -1)
    remap[kept] = np.arange(len(kept))
    assert result.outcome == "fixed"
    assert _rows(remap[fs]) <= _rows(result.faces)


def test_fix_trims_at_the_open_edge_without_closing_it():
    vs, fs = _icosphere()
    fs = fs[vs[fs].mean(axis=1)[:, 2] < 3]
    border = np.concatenate(igl.boundary_loop_all(fs))
    near = np.zeros(len(vs), bool)
    near[border] = True
    for _ in range(2):
        near[np.unique(fs[near[fs].any(axis=1)])] = True
    inside = near[fs].all(axis=1) & ~np.isin(fs, border).any(axis=1)
    fs = fs.copy()
    face = np.flatnonzero(inside)[0]
    fs[face] = fs[face, ::-1]
    found = check_mesh(vs, fs)
    assert [d.kind for d in found] == ["twisted"]
    result = fix_defect(vs, fs, found[0])
    assert len(igl.boundary_loop_all(result.faces)) == 1
    assert check_mesh(result.vertices, result.faces) == []


def test_fix_removes_the_crossing():
    vs, fs = _crease()
    result = fix_defect(vs, fs, next(d for d in check_mesh(vs, fs) if d.kind == "self"))
    assert "self" not in {d.kind for d in check_mesh(result.vertices, result.faces)}


def test_fix_returns_none_when_nothing_improves(monkeypatch):
    monkeypatch.setattr(fix, "fill_loop", lambda *args, **kwargs: None)
    vs, fs = _holed()
    assert fix_defect(vs, fs, check_mesh(vs, fs)[0]) is None


def test_fix_result_carries_the_check_of_the_new_mesh():
    vs, fs, _ = _twisted_rim()
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    expected = check_mesh(result.vertices, result.faces)
    assert [d.kind for d in result.defects] == [d.kind for d in expected]


def test_fix_never_returns_non_finite_vertices(monkeypatch):
    real = fix.fill_loop

    def broken(vertices, faces, loop, **kwargs):
        out = real(vertices, faces, loop, **kwargs)
        return None if out is None else (np.full_like(out[0], np.nan), out[1])

    monkeypatch.setattr(fix, "fill_loop", broken)
    vs, fs, _ = _twisted_rim()
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    assert result is None or np.isfinite(result.vertices).all()


def test_fix_remeshes_tiny_triangles_in_place():
    from scipy.spatial import cKDTree

    vs, fs = _split_sliver(*_icosphere(), 0)
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    assert result.outcome == "fixed"
    assert check_mesh(result.vertices, result.faces) == []
    assert igl.boundary_loop_all(result.faces) == []
    far = np.linalg.norm(vs - vs[fs[0]].mean(axis=0), axis=1) > 6
    distance, _ = cKDTree(result.vertices).query(vs[far])
    assert distance.max() < 1e-9


def test_fix_tiny_triangles_on_a_thin_tube():
    import trimesh

    tube = trimesh.creation.capsule(height=6, radius=1.5, count=(12, 12))
    vs, fs = np.asarray(tube.vertices, float), np.asarray(tube.faces)
    vs, fs = _split_sliver(vs, fs, np.argmin(np.abs(vs[fs].mean(axis=1)[:, 2])))
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    assert result.outcome == "fixed"
    assert check_mesh(result.vertices, result.faces) == []


def test_fold_over_is_fixed_without_moving_the_surface():
    import trimesh

    vs, fs = _fold_overs()
    entry = next(d for d in check_mesh(vs, fs) if d.kind == "self")
    result = fix_defect(vs, fs, entry)
    assert result.outcome == "fixed"
    surface = trimesh.Trimesh(vs, fs, process=False)
    _, distance, _ = trimesh.proximity.closest_point(surface, result.vertices)
    assert distance.max() < 2
