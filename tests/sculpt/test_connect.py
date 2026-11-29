import igl
import numpy as np
import vtk

from mosaic.sculpt.connect import (
    ConnectPreview,
    boundary_edges,
    connect_triangle,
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
