import igl
import numpy as np
import pytest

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
    import open3d as o3d

    tube = o3d.geometry.TriangleMesh.create_cylinder(
        radius=1.5, height=6, resolution=12, split=12
    )
    vs, fs = np.asarray(tube.vertices, float), np.asarray(tube.triangles, np.int64)
    vs, fs = _split_sliver(vs, fs, np.argmin(np.abs(vs[fs].mean(axis=1)[:, 2])))
    result = fix_defect(vs, fs, check_mesh(vs, fs)[0])
    assert result.outcome == "fixed"
    assert check_mesh(result.vertices, result.faces) == []


def test_fold_over_is_fixed_without_moving_the_surface():
    import open3d as o3d

    vs, fs = _fold_overs()
    entry = next(d for d in check_mesh(vs, fs) if d.kind == "self")
    result = fix_defect(vs, fs, entry)
    assert result.outcome == "fixed"
    surface = o3d.t.geometry.RaycastingScene()
    surface.add_triangles(
        o3d.core.Tensor(vs.astype(np.float32)), o3d.core.Tensor(fs.astype(np.uint32))
    )
    distance = surface.compute_distance(
        o3d.core.Tensor(result.vertices.astype(np.float32))
    ).numpy()
    assert distance.max() < 2


def _two_distant_defects():
    vs, fs = _icosphere(subdivisions=5, radius=100.0)
    top, bottom = int(np.argmax(vs[:, 2])), int(np.argmin(vs[:, 2]))
    flip = np.flatnonzero(np.isin(fs, top).any(axis=1))[0]
    fs[flip] = fs[flip, ::-1]
    return vs, fs[~np.isin(fs, bottom).any(axis=1)]


def test_fix_checks_only_the_piece_around_the_defect(monkeypatch):
    vs, fs = _two_distant_defects()
    found = check_mesh(vs, fs)
    real = fix._check
    sizes = []

    def recording(vertices, faces, *args, **kwargs):
        sizes.append(len(faces))
        return real(vertices, faces, *args, **kwargs)

    monkeypatch.setattr(fix, "_check", recording)
    fix_defect(vs, fs, next(d for d in found if d.kind == "twisted"), defects=found)
    assert sizes and max(sizes) < len(fs) / 4


def test_fix_reports_the_defects_left_in_the_whole_mesh():
    vs, fs = _two_distant_defects()
    found = check_mesh(vs, fs)
    result = fix_defect(
        vs, fs, next(d for d in found if d.kind == "twisted"), defects=found
    )
    fresh = check_mesh(result.vertices, result.faces)
    assert [d.kind for d in result.defects] == [d.kind for d in fresh] == ["hole"]
    np.testing.assert_array_equal(
        np.sort(result.defects[0].vertices), np.sort(fresh[0].vertices)
    )


def test_fix_leaves_the_mesh_outside_the_piece_untouched():
    vs, fs = _two_distant_defects()
    found = check_mesh(vs, fs)
    result = fix_defect(
        vs, fs, next(d for d in found if d.kind == "twisted"), defects=found
    )
    far = vs[:, 2] < 0
    kept = _rows(np.round(vs, 9)[fs[far[fs].all(axis=1)]].reshape(-1, 9))
    after = _rows(np.round(result.vertices, 9)[result.faces].reshape(-1, 9))
    assert kept <= after


def _sheet(z, size=12):
    x, y = np.meshgrid(np.arange(size, dtype=float), np.arange(size, dtype=float))
    vs = np.column_stack([x.ravel(), y.ravel(), np.full(x.size, z)])
    i = np.arange(size - 1)[:, None] * size + np.arange(size - 1)
    i = i.ravel()
    fs = np.vstack(
        [
            np.column_stack([i, i + 1, i + size]),
            np.column_stack([i + 1, i + size + 1, i + size]),
        ]
    )
    return vs, fs


def test_entry_crossed_by_the_fixed_spot_is_checked_again():
    lower, faces = _sheet(0.0)
    upper, _ = _sheet(0.5)
    spike = 6 * 12 + 6
    lower[spike, 2] = 1.0
    vs = np.vstack([lower, upper])
    fs = np.vstack([faces, faces + len(lower)])
    found = check_mesh(vs, fs)
    assert [d.kind for d in found] == ["self", "self"]
    entry = next(d for d in found if spike in d.vertices)
    result = fix_defect(vs, fs, entry, defects=found)
    fresh = check_mesh(result.vertices, result.faces)
    assert [d.kind for d in result.defects] == [d.kind for d in fresh]


def _tube(rows=100, sections=16, spacing=0.4):
    angle = 2 * np.pi * np.arange(sections) / sections
    z = spacing * np.arange(rows)
    vs = np.column_stack(
        [
            np.tile(np.cos(angle), rows),
            np.tile(np.sin(angle), rows),
            np.repeat(z, sections),
        ]
    )
    i = (np.arange(rows - 1)[:, None] * sections + np.arange(sections)).ravel()
    j = (i // sections) * sections + (i + 1) % sections
    fs = np.vstack(
        [
            np.column_stack([i, j, i + sections]),
            np.column_stack([j, j + sections, i + sections]),
        ]
    )
    return vs, fs


@pytest.mark.parametrize("offset", range(4, 16))
def test_entries_near_the_edge_of_the_piece_are_kept(offset):
    vs, fs = _tube()
    centre = vs[fs].mean(axis=1)[:, 2]
    fs = fs.copy()
    flip = int(np.argmin(np.abs(centre - 16)))
    fs[flip] = fs[flip, ::-1]
    vs, fs = _split_sliver(vs, fs, int(np.argmin(np.abs(centre - 16 - 0.4 * offset))))
    found = check_mesh(vs, fs)
    assert sorted(d.kind for d in found) == ["hole", "hole", "tiny", "twisted"]
    entry = next(d for d in found if d.kind == "twisted")
    result = fix_defect(vs, fs, entry, defects=found)
    fresh = check_mesh(result.vertices, result.faces)
    assert sorted(d.kind for d in result.defects) == sorted(d.kind for d in fresh)


def test_fix_all_fixes_distant_defects_in_one_round(monkeypatch):
    vs, fs = _two_distant_defects()
    found = check_mesh(vs, fs)
    rounds = []
    real = fix._lookup
    monkeypatch.setattr(
        fix, "_lookup", lambda *a, **k: rounds.append(1) or real(*a, **k)
    )
    result = fix.fix_all(vs, fs, found, {"twisted", "hole"})
    assert result.outcome == "fixed"
    assert result.defects == check_mesh(result.vertices, result.faces) == []
    assert len(rounds) == 1


def test_fix_all_fixes_neighbours_whose_pieces_overlap():
    vs, fs = _tube()
    centre = vs[fs].mean(axis=1)[:, 2]
    fs = fs.copy()
    for z in (12, 16):
        flip = int(np.argmin(np.abs(centre - z)))
        fs[flip] = fs[flip, ::-1]
    found = check_mesh(vs, fs)
    assert sorted(d.kind for d in found) == ["hole", "hole", "twisted", "twisted"]
    result = fix.fix_all(vs, fs, found, {"twisted"})
    fresh = check_mesh(result.vertices, result.faces)
    assert result.outcome == "fixed"
    assert sorted(d.kind for d in result.defects) == sorted(d.kind for d in fresh)
    assert sorted(d.kind for d in fresh) == ["hole", "hole"]


def test_fix_all_leaves_kinds_it_was_not_given():
    vs, fs = _two_distant_defects()
    result = fix.fix_all(vs, fs, check_mesh(vs, fs), {"twisted"})
    assert [d.kind for d in result.defects] == ["hole"]
    assert [d.kind for d in check_mesh(result.vertices, result.faces)] == ["hole"]


def test_fix_all_returns_none_when_nothing_is_fixed(monkeypatch):
    monkeypatch.setattr(fix, "fill_loop", lambda *args, **kwargs: None)
    vs, fs = _holed()
    assert fix.fix_all(vs, fs, check_mesh(vs, fs), {"hole"}) is None


def test_fix_all_reports_progress_up_to_the_total():
    vs, fs = _two_distant_defects()
    calls = []
    fix.fix_all(
        vs,
        fs,
        check_mesh(vs, fs),
        {"twisted", "hole"},
        progress=lambda *a: calls.append(a),
    )
    assert calls[-1] == (2, 2)


def test_fix_can_cut_away_a_whole_small_piece():
    vs, fs = _icosphere()
    tet = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float) + [30, 0, 0]
    tet_fs = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 3, 2]]) + len(vs)
    vs, fs = np.vstack([vs, tet]), np.vstack([fs, tet_fs])
    found = check_mesh(vs, fs)
    entry = next(d for d in found if (d.vertices >= len(vs) - 4).all())
    result = fix_defect(vs, fs, entry, defects=found)
    assert check_mesh(result.vertices, result.faces) == result.defects == []


def _twisted_tube():
    vs, fs = _tube(rows=60)
    centre = vs[fs].mean(axis=1)[:, 2]
    fs = fs.copy()
    for z in (4, 7, 10, 13):
        flip = int(np.argmin(np.abs(centre - z)))
        fs[flip] = fs[flip, ::-1]
    return vs, fs


def test_fix_all_check_follows_the_mean_face_area():
    from mosaic.meshing.defects.check import _face_areas

    vs, fs = _twisted_tube()
    moved = fix.fix_all(vs, fs, check_mesh(vs, fs), {"twisted"})
    before = _face_areas(vs, fs).mean()
    after = _face_areas(moved.vertices, moved.faces).mean()
    assert after > 1.005 * before

    face = int(np.argmin(np.abs(vs[fs].mean(axis=1)[:, 2] - 20)))
    a, b, c = fs[face]
    share = 0.1 * (before + after) / 2 / _face_areas(vs, fs[[face]])[0]
    vs = np.vstack([vs, vs[a] + share * (vs[b] - vs[a]) + share * (vs[c] - vs[a])])
    n = len(vs) - 1
    fs = np.vstack([np.delete(fs, face, axis=0), [[a, b, n], [b, c, n], [c, a, n]]])

    result = fix.fix_all(vs, fs, check_mesh(vs, fs), {"twisted"})
    fresh = check_mesh(result.vertices, result.faces)
    assert sorted(d.kind for d in result.defects) == sorted(d.kind for d in fresh)


def test_fix_removes_a_loose_pillow_of_two_faces():
    from mosaic.meshing.defects.check import _face_areas

    vs, fs = _icosphere()
    side = np.sqrt(0.02 * _face_areas(vs, fs).mean())
    pillow = np.array([[30, 0, 0], [30 + side, 0, 0], [30, side, 0]], float)
    n = len(vs)
    vs = np.vstack([vs, pillow])
    fs = np.vstack([fs, [[n, n + 1, n + 2], [n, n + 2, n + 1]]])
    found = check_mesh(vs, fs)
    assert [d.kind for d in found] == ["tiny"]
    result = fix_defect(vs, fs, found[0], defects=found)
    assert result.outcome == "fixed"
    assert check_mesh(result.vertices, result.faces) == result.defects == []


def test_fixing_a_twisted_spot_leaves_existing_vertices_outside_the_change():
    vs, fs, _ = _twisted_rim()
    found = check_mesh(vs, fs)
    result = fix_defect(vs, fs, found[0], defects=found)
    changed = np.zeros(len(result.vertices), dtype=bool)
    changed[result.changed] = True
    original = {tuple(p) for p in np.round(vs, 9).tolist()}
    kept = np.array(
        [tuple(p) in original for p in np.round(result.vertices, 9).tolist()]
    )
    used = np.zeros(len(result.vertices), dtype=bool)
    used[result.faces.ravel()] = True
    assert (kept | changed | ~used).all()
