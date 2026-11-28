"""
Fix a mesh problem: remove its badly shaped area, then fill the opening.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from typing import NamedTuple

import numpy as np

from ..repair import fill_loop, get_ring_vertices
from ..utils import remove_faces
from .check import MeshDefect, _group, _mask, _problems

__all__ = ["FixResult", "fix_defect"]


class FixResult(NamedTuple):
    """A fixed mesh and what changed.

    Parameters
    ----------
    vertices : np.ndarray
        New vertex coordinates.
    faces : np.ndarray
        New triangles.
    changed : np.ndarray
        Vertices of the new mesh that were cut around or added.
    outcome : str
        ``"fixed"`` when nothing is left in the changed area, ``"improved"``
        when fewer problems are left there than before.
    defects : list of MeshDefect
        Check of the new mesh.
    """

    vertices: np.ndarray
    faces: np.ndarray
    changed: np.ndarray
    outcome: str
    defects: list[MeshDefect]


def fix_defect(
    vertices: np.ndarray,
    faces: np.ndarray,
    defect: MeshDefect,
    max_rings: int = 4,
    max_hole_fraction: float = 0.15,
) -> FixResult | None:
    """Fix one problem of a mesh, topology before geometry.

    Tiny triangles are remeshed in place together with two rings around
    them. Any other badly shaped area is removed with one ring of faces
    around it and the opening is filled; a hole is filled without cutting.
    While problems are left in the changed area, the fix starts again with
    one more ring.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    defect : MeshDefect
        Entry of :py:func:`check_mesh` to fix.
    max_rings : int, optional
        Widest area around the problem, by default 4.
    max_hole_fraction : float, optional
        Hole size limit passed to the check, by default 0.15.

    Returns
    -------
    FixResult or None
        The fixed mesh, or None when no attempt left fewer problems.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    seed = np.asarray(defect.vertices, dtype=np.int64)

    around = _mask(len(vertices), get_ring_vertices(vertices, faces, seed, 1))
    before, _ = _left(vertices, faces, around, max_hole_fraction)

    attempt, first = _cut_and_fill, 0 if defect.kind == "hole" else 1
    if defect.kind == "tiny":
        attempt, first = _remesh_around, 2

    attempts = []
    for rings in range(first, max_rings + 1):
        try:
            new_vs, new_fs, area = attempt(vertices, faces, seed, rings)
        except ValueError:
            continue
        if not np.isfinite(new_vs).all():
            continue
        left, found = _left(new_vs, new_fs, area, max_hole_fraction)
        if left == 0:
            return FixResult(new_vs, new_fs, np.flatnonzero(area), "fixed", found)
        attempts.append((left, new_vs, new_fs, np.flatnonzero(area), found))
    if not attempts:
        return None
    left, new_vs, new_fs, changed, found = min(attempts, key=lambda a: a[0])
    if left < before:
        return FixResult(new_vs, new_fs, changed, "improved", found)
    return None


def _cut_and_fill(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, rings: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cut ``rings`` rings around ``seed`` and fill the openings inside."""
    import igl

    n = len(vertices)
    area = _mask(n, seed)
    remove = np.zeros(len(faces), dtype=bool)
    if rings:
        cut = _mask(n, get_ring_vertices(vertices, faces, seed, rings))
        area |= cut
        remove = cut[faces].all(axis=1)

    new_vs, new_fs, kept = remove_faces(vertices, faces, remove)
    new_area = area[kept]
    if len(new_fs) == 0:
        return new_vs, new_fs, new_area

    for loop in igl.boundary_loop_all(new_fs):
        if not new_area[loop].all():
            continue
        filled = fill_loop(new_vs, new_fs, np.asarray(loop))
        if filled is None:
            continue
        added = len(filled[0]) - len(new_vs)
        new_vs, new_fs = filled
        new_area = np.concatenate([new_area, np.ones(added, dtype=bool)])
    return new_vs, new_fs, new_area


def _remesh_around(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, rings: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Remesh ``rings`` rings around ``seed`` with the area's boundary fixed."""
    import igl

    from ..utils import _edge_lengths, remesh, to_open3d

    n = len(vertices)
    area = _mask(n, get_ring_vertices(vertices, faces, seed, rings))
    for _ in range(4):
        inside = area[faces].all(axis=1)
        sub_vs, sub_fs, kept = remove_faces(vertices, faces, ~inside)
        # An area touching itself at a vertex cannot be remeshed; widen it there.
        pinch = kept[~np.asarray(igl.is_vertex_manifold(sub_fs), dtype=bool)]
        if len(pinch) == 0:
            break
        area[get_ring_vertices(vertices, faces, pinch, 1)] = True
    else:
        raise ValueError("Area around the defect stays pinched")

    loops = igl.boundary_loop_all(sub_fs)
    boundary = np.unique(np.concatenate(loops)) if loops else np.zeros(0, np.int64)
    edge = float(np.median(_edge_lengths(sub_vs, sub_fs)))
    # More iterations let the patch drift into crossings on thin tubes.
    mesh = remesh(
        to_open3d(sub_vs, sub_fs), target_edge_length=edge, n_iter=3, feature=boundary
    )
    new_vs, new_fs = np.asarray(mesh.vertices), np.asarray(mesh.triangles)
    fixed = len(boundary)
    if not np.array_equal(new_vs[:fixed], sub_vs[boundary]):
        raise ValueError("Remeshing moved the boundary of the area")

    index = np.concatenate([kept[boundary], n + np.arange(len(new_vs) - fixed)])
    out_vs = np.vstack([vertices, new_vs[fixed:]])
    out_fs = np.vstack([faces[~inside], index[new_fs]])
    out_area = np.concatenate([area, np.ones(len(new_vs) - fixed, dtype=bool)])
    out_vs, out_fs, kept = remove_faces(out_vs, out_fs, np.zeros(len(out_fs), bool))
    return out_vs, out_fs, out_area[kept]


def _left(
    vertices: np.ndarray, faces: np.ndarray, area: np.ndarray, max_hole_fraction: float
) -> tuple[int, list[MeshDefect]]:
    """Count the problems in ``area`` and return the check of the mesh."""
    if len(faces) == 0:
        return 0, []
    found = _group(vertices, faces, *_problems(vertices, faces, max_hole_fraction))
    return sum(bool(area[d.vertices].any()) for d in found), found
