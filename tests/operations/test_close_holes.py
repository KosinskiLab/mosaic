import igl
import numpy as np

from mosaic.meshing.repair import close_holes, fill_loop, get_ring_vertices
from mosaic.meshing.utils import remove_faces


def _grid_with_holes(n, holes):
    xs, ys = np.meshgrid(np.arange(n), np.arange(n))
    vs = np.stack([xs.ravel(), ys.ravel(), np.zeros(n * n)], axis=1).astype(float)
    fs = []
    for i in range(n - 1):
        for j in range(n - 1):
            if (i, j) in holes:
                continue
            a, b, c, d = i * n + j, i * n + j + 1, (i + 1) * n + j, (i + 1) * n + j + 1
            fs += [[a, b, d], [a, d, c]]
    return vs, np.array(fs)


def _open_edges(fs):
    edges = np.sort(
        np.concatenate([fs[:, [0, 1]], fs[:, [1, 2]], fs[:, [2, 0]]]), axis=1
    )
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return int((counts == 1).sum())


def test_fills_holes_touching_at_a_vertex():
    vs, fs = _grid_with_holes(6, {(1, 1), (2, 2)})
    filled = close_holes(vs, fs, 10)
    assert _open_edges(filled) == 4 * 5


def test_fills_hole_next_to_flipped_face():
    vs, fs = _grid_with_holes(6, {(2, 2)})
    touching = np.flatnonzero(np.isin(fs, [14, 15]).sum(axis=1) == 2)[0]
    fs[touching] = fs[touching][::-1]
    filled = close_holes(vs, fs, 10)
    assert _open_edges(filled) == 4 * 5


def test_keeps_majority_orientation():
    vs, fs = _grid_with_holes(6, {(2, 2)})
    fs[0] = fs[0][::-1]
    filled = close_holes(vs, fs, 10)
    np.testing.assert_array_equal(filled[1 : len(fs)], fs[1:])


def _mobius(n, w):
    t, s = np.meshgrid(
        np.linspace(0, 2 * np.pi, n, endpoint=False), np.linspace(-1, 1, w + 1)
    )
    r = 3 + s.T * np.cos(t.T / 2)
    vs = np.stack([r * np.cos(t.T), r * np.sin(t.T), s.T * np.sin(t.T / 2)], -1)
    fs = []
    for i in range(n):
        for j in range(w):
            a, b = i * (w + 1) + j, i * (w + 1) + j + 1
            if i == n - 1:
                c, d = w - j, w - j - 1
            else:
                c, d = a + w + 1, b + w + 1
            fs += [[a, c, b], [b, c, d]]
    return vs.reshape(-1, 3), np.array(fs)


def _orientation_conflicts(fs):
    directed = np.concatenate([fs[:, [0, 1]], fs[:, [1, 2]], fs[:, [2, 0]]])
    return len(directed) - len(np.unique(directed, axis=0))


def test_does_not_add_orientation_conflicts_to_non_orientable_surface():
    vs, fs = _mobius(60, 4)
    filled = close_holes(vs, fs, 1)
    assert _orientation_conflicts(filled) <= _orientation_conflicts(fs)


def test_accepts_mesh_without_faces():
    filled = close_holes(np.zeros((3, 3)), np.zeros((0, 3), dtype=int), 10)
    assert len(filled) == 0


def test_fill_does_not_reuse_existing_edges():
    vs, fs = _grid_with_holes(6, {(1, 2), (2, 1)})
    filled = close_holes(vs, fs, 10)
    edges = np.sort(
        np.concatenate([filled[:, [0, 1]], filled[:, [1, 2]], filled[:, [2, 0]]]),
        axis=1,
    )
    _, counts = np.unique(edges, axis=0, return_counts=True)
    assert counts.max() <= 2


def test_ring_vertices_of_a_grid_corner():
    vs, fs = _grid_with_holes(4, set())
    np.testing.assert_array_equal(get_ring_vertices(vs, fs, [0], n=1), [0, 1, 4, 5])
    np.testing.assert_array_equal(
        get_ring_vertices(vs, fs, [0], n=2), [0, 1, 2, 4, 5, 6, 8, 9, 10]
    )


def test_remove_faces_drops_unused_vertices():
    vs, fs = _grid_with_holes(3, set())
    remove = np.zeros(len(fs), bool)
    remove[[0, 1]] = True
    new_vs, new_fs, kept = remove_faces(vs, fs, remove)
    assert 0 not in kept
    np.testing.assert_array_equal(kept[new_fs], fs[~remove])
    np.testing.assert_array_equal(new_vs, vs[kept])


def test_fill_loop_closes_one_hole_and_keeps_the_other():
    vs, fs = _grid_with_holes(8, {(1, 1), (5, 5)})
    loops = igl.boundary_loop_all(fs)
    inner = [l for l in loops if len(l) == 4]
    outer = max(loops, key=len)
    new_vs, new_fs = fill_loop(vs, fs, np.asarray(inner[0]))
    after = igl.boundary_loop_all(new_fs)
    assert len(after) == len(loops) - 1
    assert sorted(max(after, key=len)) == sorted(outer)


def test_fill_loop_keeps_the_patch_when_fairing_fails(monkeypatch):
    from mosaic.meshing import repair

    monkeypatch.setattr(
        repair, "fair_mesh", lambda vs, *args, **kwargs: np.full_like(vs, np.nan)
    )
    vs, fs = _grid_with_holes(8, {(3, 3)})
    loop = next(l for l in igl.boundary_loop_all(fs) if len(l) == 4)
    new_vs, new_fs = fill_loop(vs, fs, np.asarray(loop))
    assert np.isfinite(new_vs).all()
    assert len(new_fs) > len(fs)


def _noisy_sphere():
    import trimesh

    sphere = trimesh.creation.icosphere(subdivisions=6, radius=100)
    vs = np.asarray(sphere.vertices, float)
    vs = vs + np.random.default_rng(0).normal(0, 0.5, vs.shape)
    return vs, np.asarray(sphere.faces)


def test_fairing_a_patch_matches_the_whole_mesh_solve():
    from mosaic.meshing import repair

    vs, fs = _noisy_sphere()
    vids = get_ring_vertices(vs, fs, get_ring_vertices(vs, fs, [0], 3), 2)
    centre = vs.mean(axis=0)
    scale = np.std(vs - centre)
    whole = repair._fair_mesh((vs - centre) / scale, fs, vids) * scale + centre
    faired = repair.fair_mesh(vs, fs, vids)
    np.testing.assert_allclose(faired, whole, atol=1e-6)


def test_fairing_ignores_trouble_far_from_the_patch(monkeypatch):
    import scipy.sparse

    from mosaic.meshing import repair

    vs, fs = _noisy_sphere()
    vids = get_ring_vertices(vs, fs, [int(np.argmax(vs[:, 2]))], 3)
    real = repair._robust_laplacian

    def poisoned(V, F, *args, **kwargs):
        L, M = real(V, F, *args, **kwargs)
        mass = M.diagonal().copy()
        mass[V[:, 2] < -0.5] = np.nan
        return L, scipy.sparse.diags(mass).tocsc()

    monkeypatch.setattr(repair, "_robust_laplacian", poisoned)
    faired = repair.fair_mesh(vs, fs, vids)
    assert np.isfinite(faired).all()


def test_fairing_returns_untouched_vertices_exactly():
    from mosaic.meshing import repair

    vs, fs = _noisy_sphere()
    vids = get_ring_vertices(vs, fs, [0], 3)
    faired = repair.fair_mesh(vs, fs, vids)
    outside = np.setdiff1d(np.arange(len(vs)), vids)
    np.testing.assert_array_equal(faired[outside], vs[outside])
