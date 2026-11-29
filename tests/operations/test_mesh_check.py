import numpy as np
import open3d as o3d

from mosaic.meshing.defects.check import check_mesh
from mosaic.meshing.utils import to_open3d
from mosaic.parametrization import TriangularMesh

from .test_close_holes import _mobius


def _sphere(resolution=10):
    sphere = o3d.geometry.TriangleMesh.create_sphere(radius=10, resolution=resolution)
    return np.asarray(sphere.vertices), np.asarray(sphere.triangles)


def _touching_tetrahedra():
    tet = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
    vs = np.concatenate([tet, -tet[1:]])
    fs = np.array(
        [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]
        + [[0, 4, 5], [0, 6, 4], [0, 5, 6], [4, 6, 5]]
    )
    return vs, fs


def test_closed_sphere_has_no_defects():
    assert check_mesh(*_sphere()) == []


def test_small_hole_is_a_defect():
    vs, fs = _sphere()
    defects = check_mesh(vs, fs[1:])
    assert [d.kind for d in defects] == ["hole"]


def test_large_opening_is_not_a_defect():
    vs, fs = _sphere()
    assert check_mesh(vs, fs[(vs[fs][:, :, 2].max(axis=1) < 4)]) == []


def test_non_orientable_surface_has_a_twisted_spot():
    assert "twisted" in {d.kind for d in check_mesh(*_mobius(60, 4))}


def test_self_touching_vertex_is_a_twisted_spot():
    assert [d.kind for d in check_mesh(*_touching_tetrahedra())] == ["twisted"]


def test_fin_triangle_gives_a_non_manifold_edge():
    vs, fs = _sphere()
    a, b = fs[40, :2]
    vs = np.vstack([vs, (vs[a] + vs[b]) * 0.6])
    fs = np.vstack([fs, [a, b, len(vs) - 1]])
    assert "nonmanifold" in {d.kind for d in check_mesh(vs, fs)}


def test_mesh_without_faces_has_no_defects():
    assert check_mesh(np.zeros((3, 3)), np.zeros((0, 3), dtype=int)) == []


def test_replaced_model_is_checked_again():
    vs, fs = _sphere()
    assert TriangularMesh(to_open3d(vs, fs)).defects == []
    assert TriangularMesh(to_open3d(vs, fs[1:]), repair=False).defects != []


def test_checking_one_mesh_does_not_block_another(monkeypatch):
    import threading
    import time

    from mosaic import meshing

    def slow_for_big(vertices, faces):
        if len(faces) > 1000:
            time.sleep(1.0)
        return []

    monkeypatch.setattr(meshing, "check_mesh", slow_for_big)
    big = TriangularMesh(to_open3d(*_sphere(resolution=40)), repair=False)
    small = TriangularMesh(to_open3d(*_sphere()), repair=False)
    worker = threading.Thread(target=lambda: big.defects)
    worker.start()
    time.sleep(0.1)
    start = time.perf_counter()
    _ = small.defects
    elapsed = time.perf_counter() - start
    worker.join()
    assert elapsed < 0.5


def _icosphere(subdivisions=3, radius=10.0):
    sphere = o3d.geometry.TriangleMesh.create_icosahedron(radius)
    sphere = sphere.subdivide_midpoint(subdivisions)
    vs = np.asarray(sphere.vertices, float)
    vs = radius * vs / np.linalg.norm(vs, axis=1, keepdims=True)
    return vs, np.asarray(sphere.triangles, np.int64)


def _split_sliver(vs, fs, face):
    a, b, c = fs[face]
    vs = np.vstack([vs, vs[a] + 0.03 * (vs[b] - vs[a]) + 0.01 * (vs[c] - vs[a])])
    n = len(vs) - 1
    rest = np.delete(fs, face, axis=0)
    return vs, np.vstack([rest, [[a, b, n], [b, c, n], [c, a, n]]])


def _twisted_rim():
    vs, fs = _icosphere()
    ring = np.isin(fs, 0).any(axis=1)
    removed = np.unique(fs[ring])
    fs = fs[~ring].copy()
    rim = np.flatnonzero(np.isin(fs, removed).any(axis=1))[0]
    fs[rim] = fs[rim, ::-1]
    return vs, fs, removed[removed != 0]


def _crease():
    nx, ny = 8, 14
    xs, ys = np.meshgrid(np.arange(nx, dtype=float), np.arange(ny, dtype=float))
    u, x = ys.ravel(), xs.ravel()
    y = np.where(u <= 6, u, 6 - (u - 6) * np.cos(np.radians(25)))
    z = np.where(u <= 6, 0, (u - 6) * np.sin(np.radians(25)))
    z = np.where(u > 7, z - (u - 7) * 3.0, z)
    fs = []
    for i in range(ny - 1):
        for j in range(nx - 1):
            a, b = i * nx + j, i * nx + j + 1
            c, d = (i + 1) * nx + j, (i + 1) * nx + j + 1
            fs += [[a, b, d], [a, d, c]]
    return np.stack([x, y, z], axis=1), np.array(fs)


def test_split_slivers_are_tiny_triangles():
    assert [d.kind for d in check_mesh(*_split_sliver(*_icosphere(), 0))] == ["tiny"]


def test_hole_on_a_twisted_rim_is_part_of_the_twisted_area():
    vs, fs, rim = _twisted_rim()
    found = check_mesh(vs, fs)
    assert [d.kind for d in found] == ["twisted"]
    assert np.isin(rim, found[0].vertices).all()


def test_clean_hole_stays_a_hole():
    vs, fs = _icosphere()
    assert [d.kind for d in check_mesh(vs, fs[~np.isin(fs, 0).any(axis=1)])] == ["hole"]


def test_crease_diving_through_the_surface_is_a_self_intersection():
    assert [d.kind for d in check_mesh(*_crease())] == ["self"]


def test_two_separate_tiny_spots_are_two_entries():
    vs, fs = _icosphere()
    top = int(np.argmax(vs[fs].mean(axis=1)[:, 2]))
    bottom = int(np.argmin(vs[fs].mean(axis=1)[:, 2]))
    vs, fs = _split_sliver(vs, fs, max(top, bottom))
    vs, fs = _split_sliver(vs, fs, min(top, bottom))
    assert [d.kind for d in check_mesh(vs, fs)] == ["tiny", "tiny"]


def test_duplicate_vertices_do_not_warn():
    import warnings

    vs, fs = _icosphere()
    a, b, c = fs[0]
    vs = np.vstack([vs, vs[a]])
    copy = len(vs) - 1
    fs = np.vstack([fs, [[a, copy, b], [copy, a, c]]])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        check_mesh(vs, fs)


def _fold_overs():
    from pathlib import Path

    data = np.load(Path(__file__).parent / "data" / "mitochondria_fold_overs.npz")
    return data["vertices"].astype(float), data["faces"].astype(np.int64)


def test_fold_overs_far_apart_are_separate_entries():
    kinds = [d.kind for d in check_mesh(*_fold_overs())]
    assert kinds.count("self") == 2


def _sheet(origin, u, v, n=5):
    i, j = np.meshgrid(np.arange(n, dtype=float), np.arange(n, dtype=float))
    vs = origin + i.ravel()[:, None] * u + j.ravel()[:, None] * v
    fs = []
    for r in range(n - 1):
        for c in range(n - 1):
            a, b, d, e = r * n + c, r * n + c + 1, (r + 1) * n + c, (r + 1) * n + c + 1
            fs += [[a, b, e], [a, e, d]]
    return vs, np.array(fs)


def test_flat_sheets_crossing_each_other_are_found():
    va, fa = _sheet(np.zeros(3), np.array([1.0, 0, 0]), np.array([0, 1.0, 0]))
    vb, fb = _sheet(
        np.array([2.1, 0.3, -2.1]), np.array([0, 0.9, 0]), np.array([0, 0, 1.05])
    )
    vs, fs = np.vstack([va, vb]), np.vstack([fa, fb + len(va)])
    assert "self" in {d.kind for d in check_mesh(vs, fs)}


def test_crossings_are_the_same_in_small_batches():
    from mosaic.meshing.defects.check import _crossing_vertices

    vs, fs = _fold_overs()
    whole = _crossing_vertices(vs, fs)
    assert whole.any()
    np.testing.assert_array_equal(_crossing_vertices(vs, fs, batch=7), whole)


def test_a_tilted_flat_surface_does_not_cross_itself():
    from scipy.spatial import Delaunay

    rng = np.random.default_rng(1)
    flat = rng.random((200, 2)) * 10
    tilt, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    vs = np.c_[flat, np.zeros(len(flat))] @ tilt.T
    fs = Delaunay(flat).simplices.astype(np.int64)
    assert "self" not in {d.kind for d in check_mesh(vs, fs)}
