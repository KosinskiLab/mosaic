import igl
import numpy as np
import vtk

from mosaic.meshing.utils import _orientation_conflicts
from mosaic.sculpt.connect import (
    ConnectIndex,
    ConnectPreview,
    add_connection,
    boundary_edges,
    connect_triangle,
    next_base_edge,
    plan_triangle,
    remove_connection,
    snap_vertex,
)


def grid(n, x0=0.0):
    xs, ys = np.meshgrid(np.arange(n) + x0, np.arange(n), indexing="ij")
    vertices = np.c_[xs.ravel(), ys.ravel(), np.zeros(n * n)].astype(float)
    faces = []
    for i in range(n - 1):
        for j in range(n - 1):
            a, b = i * n + j, (i + 1) * n + j
            c, d = b + 1, a + 1
            faces += [[a, b, c], [a, c, d]]
    return vertices, np.array(faces)


def two_patches():
    v1, f1 = grid(3)
    v2, f2 = grid(3, x0=4.0)
    return np.vstack([v1, v2]), np.vstack([f1, f2 + len(v1)])


def test_boundary_edges_of_a_patch():
    _, faces = grid(3)
    edges = boundary_edges(faces)
    assert edges.shape == (8, 2)
    assert set(edges.ravel()) == {0, 1, 2, 3, 5, 6, 7, 8}


def test_snap_prefers_a_boundary_vertex_within_reach():
    vertices, faces = grid(3)
    mask = np.zeros(len(vertices), dtype=bool)
    mask[np.unique(boundary_edges(faces))] = True
    face = next(i for i, f in enumerate(faces) if 4 in f and 3 in f)
    point = np.array([0.9, 1.0, 0.0])
    assert snap_vertex(vertices, faces, face, point, mask, reach=1.5) != 4
    assert mask[snap_vertex(vertices, faces, face, point, mask, reach=1.5)]
    assert snap_vertex(vertices, faces, face, point, mask, reach=0.01) == 4
    assert snap_vertex(vertices, faces, -1, point, mask, reach=1.5) == -1


def test_connect_winds_to_agree_with_a_shared_edge():
    vertices, faces = grid(3)
    vertices = np.vstack([vertices, [[-1.0, 1.0, 0.0]]])
    face = next(f for f in faces if 0 in f and 1 in f and 3 not in f)
    a, b = 1, 0
    for pick in ([a, b, 9], [b, a, 9]):
        row = connect_triangle(vertices, faces, pick)
        assert row is not None
        directed = {(row[i], row[(i + 1) % 3]) for i in range(3)}
        face_directed = {(face[i], face[(i + 1) % 3]) for i in range(3)}
        assert not directed & face_directed


def test_bridge_triangles_merge_two_loops():
    vertices, faces = two_patches()
    assert len(igl.boundary_loop_all(faces)) == 2
    for picks in ([6, 9, 7], [9, 10, 7]):
        row = connect_triangle(vertices, faces, picks)
        assert row is not None
        faces = np.vstack([faces, row])
    assert len(igl.boundary_loop_all(faces)) == 1


def test_existing_degenerate_and_third_face_are_refused():
    vertices, faces = grid(3)
    assert connect_triangle(vertices, faces, faces[0][::-1]) is None
    assert connect_triangle(vertices, faces, [0, 1, 1]) is None
    assert connect_triangle(vertices, faces, [0, 1, 2]) is None
    assert connect_triangle(vertices, faces, [0, 4, 5]) is None


def test_edge_with_two_faces_is_refused_without_contradiction():
    vertices = np.array(
        [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1]], dtype=float
    )
    faces = np.array([[0, 1, 2], [0, 1, 3]])
    assert connect_triangle(vertices, faces, [1, 0, 4]) is None
    assert connect_triangle(vertices, faces, [2, 3, 4]) is not None


def test_contradicting_windings_are_refused():
    vertices = np.array(
        [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [2, 2, 0]], dtype=float
    )
    faces = np.array([[0, 1, 2], [4, 3, 1]])
    assert connect_triangle(vertices, faces, [1, 2, 4]) is None


def test_area_normals_wind_a_triangle_without_a_shared_edge():
    vertices, faces = grid(3)
    vertices = np.vstack([vertices, [[-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]]])
    for picks in ([0, 9, 10], [0, 10, 9]):
        row = connect_triangle(vertices, faces, picks)
        a, b, c = vertices[row]
        assert np.cross(b - a, c - a)[2] > 0


def opposite_pieces(n_right):
    v1, f1 = grid(3)
    v2, f2 = grid(n_right, x0=4.0)
    vertices = np.vstack([v1, v2])
    faces = np.vstack([f1, [[6, 9, 7]], (f2 + len(v1))[:, ::-1]])
    return vertices, faces, np.arange(len(f1) + 1), len(f1) + 1 + np.arange(len(f2))


def test_bridging_opposite_pieces_flips_the_smaller():
    for n_right in (3, 4):
        vertices, faces, left, right = opposite_pieces(n_right)
        plan = plan_triangle(vertices, faces, [9, 7, 10])
        assert plan.row is not None
        smaller = right if len(right) < len(left) else left
        assert np.array_equal(np.sort(plan.flip), smaller)
        joined = add_connection(faces, plan.row, faces[plan.flip])
        assert _orientation_conflicts(joined) == 0
        assert connect_triangle(vertices, faces, [9, 7, 10]) is None


def test_contradiction_within_one_piece_is_refused():
    vertices = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [1, -1, 1]], dtype=float)
    faces = np.array([[0, 1, 2], [1, 2, 3]])
    plan = plan_triangle(vertices, faces, [0, 1, 3])
    assert plan.row is None
    assert plan.reason


def test_refusals_carry_a_reason():
    vertices, faces = grid(3)
    for picks in ([0, 1, 1], [0, 1, 2], faces[0][::-1], [0, 4, 5]):
        plan = plan_triangle(vertices, faces, picks)
        assert plan.row is None
        assert plan.reason
    vertices = np.vstack([vertices, [[-1.0, 1.0, 0.0]]])
    assert plan_triangle(vertices, faces, [1, 0, 9]).reason == ""


def test_remove_connection_undoes_add_connection():
    vertices, faces, _, _ = opposite_pieces(3)
    plan = plan_triangle(vertices, faces, [9, 7, 10])
    flipped = faces[plan.flip]
    joined = add_connection(faces, plan.row, flipped)
    assert np.array_equal(remove_connection(joined, plan.row, flipped), faces)
    rotated = joined.copy()
    rotated[-1] = rotated[-1][::-1]
    assert np.array_equal(remove_connection(rotated, plan.row, flipped), faces)
    assert np.array_equal(
        add_connection(remove_connection(joined, plan.row, flipped), plan.row, flipped),
        joined,
    )


def test_preview_shows_and_hides():
    renderer = vtk.vtkRenderer()
    preview = ConnectPreview(renderer, (0, 1, 0), (1, 0, 0))
    vertices, faces = grid(3)
    preview.show(vertices, boundary_edges(faces), [0, 1], np.array([0, 1, 3]), True)
    actors = list(renderer.GetActors())
    assert actors and not any(a.GetPickable() for a in actors)
    preview.show(vertices, np.zeros((0, 2), int), [], np.array([0, 1, 3]), False)
    actors = list(renderer.GetActors())
    assert len(actors) == 1
    assert actors[0].GetProperty().GetColor() == (1, 0, 0)
    preview.hide()
    assert renderer.GetActors().GetNumberOfItems() == 0


def test_preview_draws_the_hover_dot_apart_from_the_picks():
    renderer = vtk.vtkRenderer()
    preview = ConnectPreview(renderer, (0, 1, 0), (1, 0, 0))
    vertices, _ = grid(3)
    preview.show(vertices, np.zeros((0, 2), int), [0, 1], None, True, hover=4)
    sizes = [a.GetProperty().GetPointSize() for a in renderer.GetActors()]
    assert len(sizes) == 2 and sizes[0] != sizes[1]


def test_index_answers_like_the_whole_mesh():
    vertices, faces = two_patches()
    faces = np.vstack([faces, connect_triangle(vertices, faces, [6, 9, 7])])
    mask = np.zeros(len(vertices), dtype=bool)
    mask[np.unique(boundary_edges(faces))] = True
    index = ConnectIndex(vertices, faces)
    assert np.array_equal(index.edges, boundary_edges(faces))
    assert index.reach == 1.0
    rng = np.random.default_rng(0)
    for face in range(len(faces)):
        point = vertices[faces[face]].mean(axis=0) + rng.normal(0, 0.3, 3)
        expected = snap_vertex(vertices, faces, face, point, mask, index.reach)
        assert index.snap(vertices, face, point, mask) == expected
    assert index.snap(vertices, -1, vertices[0], mask) == -1
    for picks in rng.integers(0, len(vertices), size=(300, 3)):
        expected = plan_triangle(vertices, faces, picks)
        plan = index.plan(vertices, picks)
        assert (plan.row is None) == (expected.row is None)
        assert plan.row is None or np.array_equal(plan.row, expected.row)
        assert np.array_equal(plan.flip, expected.flip)


def test_index_flips_whole_pieces():
    vertices, faces, left, _ = opposite_pieces(4)
    plan = ConnectIndex(vertices, faces).plan(vertices, [9, 7, 10])
    assert np.array_equal(plan.flip, left)


def test_base_edge_follows_the_snapped_vertex():
    vertices, faces = two_patches()
    vertices = np.vstack([vertices, [[3.0, -1.0, 0.0]]])
    faces = np.vstack([faces, [[6, 9, 7]]])
    assert set(next_base_edge(vertices, faces, (6, 9, 7), 10)) == {9, 7}
    assert set(next_base_edge(vertices, faces, (6, 9, 7), 18)) == {6, 9}
    closed = np.vstack([faces, [[9, 6, 18]], [[7, 9, 10]]])
    assert next_base_edge(vertices, closed, (6, 9, 7), 10) is None
