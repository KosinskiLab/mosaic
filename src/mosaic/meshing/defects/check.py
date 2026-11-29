"""
Find mesh problems and group them into the places a fix works on.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

from ..repair import get_ring_vertices

__all__ = ["KINDS", "Kind", "MeshDefect", "check_mesh"]


class Kind(NamedTuple):
    """How a defect kind is named and which setting shows it."""

    label: str
    plural: str
    setting: str


KINDS = {
    "twisted": Kind("Twisted spot", "Twisted spots", "mesh_check_twisted"),
    "nonmanifold": Kind(
        "Non-manifold edge", "Non-manifold edges", "mesh_check_nonmanifold"
    ),
    "self": Kind("Self-intersection", "Self-intersections", "mesh_check_self"),
    "tiny": Kind("Tiny triangles", "Tiny triangles", "mesh_check_tiny"),
    "hole": Kind("Hole", "Holes", "mesh_check_holes"),
}


@dataclass(frozen=True, eq=False)
class MeshDefect:
    """A problem on a triangle mesh.

    Parameters
    ----------
    kind : str
        A key of :py:data:`KINDS`.
    vertices : np.ndarray
        Indices of the vertices the problem covers.
    """

    kind: str
    vertices: np.ndarray


def check_mesh(
    vertices: np.ndarray,
    faces: np.ndarray,
    max_hole_fraction: float = 0.15,
    fold_degrees: float = 120.0,
    fold_rings: int = 2,
) -> list[MeshDefect]:
    """Find a mesh's badly shaped areas and holes.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangle vertex indices, shape (M, 3).
    max_hole_fraction : float, optional
        A hole counts when its area is below this fraction of the area of
        the connected piece it borders. Larger openings are taken as intended.
    fold_degrees : float, optional
        Neighbouring faces meeting at a smaller angle count as folded, by
        default 120. Healthy surface on the PR8-TS23 meshes meets at 171 to
        180 degrees.
    fold_rings : int, optional
        Folds join problems into one area only within this many rings of a
        problem, by default 2, so the natural folds of a tightly curved
        membrane do not chain distant spots together.

    Returns
    -------
    list of MeshDefect
        One entry per badly shaped area, named after its worst kind, then one
        per hole whose rim touches no badly shaped area.
    """
    faces = np.asarray(faces, dtype=np.int64)
    if len(faces) == 0:
        return []
    vertices = np.asarray(vertices, dtype=np.float64)
    face_area = _face_areas(vertices, faces)
    hole_area = _hole_areas(vertices, faces, face_area, max_hole_fraction)
    tiny_area = 0.1 * float(face_area.mean())
    return _check(vertices, faces, hole_area, tiny_area, fold_degrees, fold_rings)


def _hole_areas(
    vertices: np.ndarray,
    faces: np.ndarray,
    face_area: np.ndarray,
    max_hole_fraction: float,
) -> np.ndarray:
    """Return per vertex the largest area of a hole on its connected piece."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = len(vertices)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]]])
    adjacency = coo_matrix(
        (np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n)
    )
    count, piece = connected_components(adjacency, directed=False)
    piece_area = np.bincount(piece[faces[:, 0]], weights=face_area, minlength=count)
    return max_hole_fraction * piece_area[piece]


def _check(
    vertices: np.ndarray,
    faces: np.ndarray,
    hole_area: np.ndarray,
    tiny_area: float,
    fold_degrees: float = 120.0,
    fold_rings: int = 2,
    ignore: np.ndarray | None = None,
) -> list[MeshDefect]:
    """Run :py:func:`check_mesh` with its area thresholds given.

    Vertices in the ``ignore`` mask are never marked and no hole has them on
    its rim, for the cut edge of a piece of a larger mesh.
    """
    if len(faces) == 0:
        return []
    holes, marks, fold = _problems(vertices, faces, hole_area, tiny_area, fold_degrees)
    if ignore is not None:
        holes = [h for h in holes if not ignore[h.vertices].any()]
        marks = {kind: mark & ~ignore for kind, mark in marks.items()}
    return _group(vertices, faces, holes, marks, fold, fold_rings)


def _face_areas(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    tri = vertices[faces]
    return 0.5 * np.linalg.norm(
        np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1
    )


def _problems(
    vertices: np.ndarray,
    faces: np.ndarray,
    hole_area: np.ndarray,
    tiny_area: float,
    fold_degrees: float,
) -> tuple[list[MeshDefect], dict[str, np.ndarray], np.ndarray]:
    """Return the holes, a vertex mask per bad kind, and the folded vertices."""
    import igl
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = len(vertices)
    directed = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    undirected = np.sort(directed, axis=1)
    _, inverse, counts = np.unique(
        undirected[:, 0] * n + undirected[:, 1], return_inverse=True, return_counts=True
    )
    uses = counts[inverse]

    holes = []
    boundary = directed[uses == 1]
    if len(boundary):
        loops = coo_matrix(
            (np.ones(len(boundary)), (boundary[:, 0], boundary[:, 1])), shape=(n, n)
        )
        _, loop = connected_components(loops, directed=False)
        edge_loop = loop[boundary[:, 0]]
        cross = np.cross(vertices[boundary[:, 0]], vertices[boundary[:, 1]])
        for label in np.unique(edge_loop):
            mask = edge_loop == label
            area = 0.5 * np.linalg.norm(cross[mask].sum(axis=0))
            edges = boundary[mask]
            if area < hole_area[edges[0, 0]]:
                holes.append(MeshDefect("hole", np.unique(edges)))

    marks = {}
    pairs = directed[uses == 2]
    keys, dcounts = np.unique(pairs[:, 0] * n + pairs[:, 1], return_counts=True)
    repeated = keys[dcounts > 1]
    used = np.zeros(n, dtype=bool)
    used[faces.ravel()] = True
    manifold = np.ones(n, dtype=bool)
    result = np.asarray(igl.is_vertex_manifold(faces), dtype=bool)
    manifold[: len(result)] = result
    twisted = np.union1d(
        np.concatenate([repeated // n, repeated % n]), np.flatnonzero(~manifold & used)
    )
    if len(twisted):
        marks["twisted"] = _mask(n, twisted)

    shared = np.unique(undirected[uses > 2])
    if len(shared):
        marks["nonmanifold"] = _mask(n, shared)

    tiny = _face_areas(vertices, faces) < tiny_area
    if tiny.any():
        marks["tiny"] = _mask(n, faces[tiny].ravel())

    edges, angles = _interior_angles(vertices, faces)
    fold = _mask(n, edges[angles < fold_degrees].ravel())

    crossing = _crossing_vertices(vertices, faces)
    if crossing.any():
        marks["self"] = crossing
    return holes, marks, fold


def _crossing_vertices(
    vertices: np.ndarray, faces: np.ndarray, batch: int = 1_000_000
) -> np.ndarray:
    """Mark the vertices of triangles that pass through each other.

    Every edge is cast as a ray; a hit strictly between its ends on a triangle
    sharing neither end is a crossing. Open3D's spatial index keeps this near
    linear, unlike testing every pair of triangles. Rays go in batches of
    ``batch`` edges, which bounds the memory of the hit lists.
    """
    import open3d as o3d

    n = len(vertices)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges = np.sort(edges, axis=1)
    keys = np.unique(edges[:, 0] * n + edges[:, 1])
    edges = np.stack([keys // n, keys % n], axis=1)
    # Open3D casts in float32; centring keeps the precision of large coordinates.
    points = (vertices - vertices.mean(axis=0)).astype(np.float32)
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(
        o3d.core.Tensor(points), o3d.core.Tensor(faces.astype(np.uint32))
    )

    marked = [np.zeros(0, dtype=np.int64)]
    for first in range(0, len(edges), batch):
        part = edges[first : first + batch]
        start, end = points[part[:, 0]], points[part[:, 1]]
        hits = scene.list_intersections(
            o3d.core.Tensor(np.hstack([start, end - start]))
        )
        ray = np.repeat(np.arange(len(part)), np.diff(hits["ray_splits"].numpy()))
        hit = faces[hits["primitive_ids"].numpy().astype(np.int64)]
        t = hits["t_hit"].numpy()
        shares_end = (hit == part[ray, :1]).any(axis=1) | (hit == part[ray, 1:]).any(
            axis=1
        )
        crossing = (t > 1e-6) & (t < 1 - 1e-6) & ~shares_end
        ray, hit = ray[crossing], hit[crossing]
        a, b, c = (vertices[hit[:, i]] for i in range(3))
        normal = np.cross(b - a, c - a)
        normal /= np.linalg.norm(normal, axis=1, keepdims=True)
        start, end = vertices[part[ray, 0]], vertices[part[ray, 1]]
        # Ends this close to the plane only graze it; float noise can flip their sign.
        near = 1e-6 * np.linalg.norm(end - start, axis=1)
        d0 = np.einsum("ij,ij->i", start - a, normal)
        d1 = np.einsum("ij,ij->i", end - a, normal)
        crossing = (d0 * d1 < 0) & (np.minimum(abs(d0), abs(d1)) > near)
        marked += [hit[crossing].ravel(), part[ray[crossing]].ravel()]
    return _mask(n, np.concatenate(marked))


def _interior_angles(
    vertices: np.ndarray, faces: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Return each interior edge and the angle in degrees between its faces.

    Flat surface gives 180 degrees, a surface folded back onto itself 0.
    """
    corners = np.concatenate(
        [faces[:, [0, 1, 2]], faces[:, [1, 2, 0]], faces[:, [2, 0, 1]]]
    )
    key = np.sort(corners[:, :2], axis=1)
    order = np.lexsort(key.T[::-1])
    key, corners = key[order], corners[order]
    first = np.flatnonzero((key[1:] == key[:-1]).all(axis=1))
    a, b = vertices[corners[first, 0]], vertices[corners[first, 1]]
    length = np.linalg.norm(b - a, axis=1, keepdims=True)
    direction = (b - a) / np.maximum(length, 1e-12)

    def across(points: np.ndarray) -> np.ndarray:
        v = points - a
        v = v - (v * direction).sum(axis=1, keepdims=True) * direction
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

    cos = (
        across(vertices[corners[first, 2]]) * across(vertices[corners[first + 1, 2]])
    ).sum(axis=1)
    return key[first], np.degrees(np.arccos(np.clip(cos, -1.0, 1.0)))


def _group(
    vertices: np.ndarray,
    faces: np.ndarray,
    holes: list[MeshDefect],
    marks: dict[str, np.ndarray],
    fold: np.ndarray,
    fold_rings: int,
) -> list[MeshDefect]:
    """Join bad vertices and folds into areas; holes on their rim join too."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = len(fold)
    bad = np.zeros(n, dtype=bool)
    for mask in marks.values():
        bad |= mask
    if not bad.any():
        return holes
    fold = fold & _mask(
        n, get_ring_vertices(vertices, faces, np.flatnonzero(bad), fold_rings)
    )

    near = _mask(n, get_ring_vertices(vertices, faces, np.flatnonzero(bad | fold), 1))
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges = edges[near[edges].all(axis=1)]
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n))
    _, labels = connected_components(graph, directed=False)

    found, absorbed = [], set()
    for label in np.unique(labels[bad]):
        touch = near & (labels == label)
        region = touch & (bad | fold)
        for k, hole in enumerate(holes):
            if touch[hole.vertices].any():
                region[hole.vertices] = True
                absorbed.add(k)
        kind = next(k for k in KINDS if k in marks and marks[k][touch].any())
        found.append(MeshDefect(kind, np.flatnonzero(region)))
    return found + [h for k, h in enumerate(holes) if k not in absorbed]


def _mask(n: int, indices: np.ndarray) -> np.ndarray:
    mask = np.zeros(n, dtype=bool)
    mask[indices] = True
    return mask
