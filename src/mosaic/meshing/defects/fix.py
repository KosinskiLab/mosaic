"""
Fix a mesh problem: remove its badly shaped area, then fill the opening.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from typing import NamedTuple

import numpy as np

from ..repair import fill_loop, get_ring_vertices
from ..utils import remove_faces
from .check import _FOLD_DEGREES, MeshDefect, _group, _interior_angles, _mask, _problems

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

    A badly shaped area is removed with one ring of faces around it and the
    opening is filled; a hole is filled without cutting. While problems are
    left in the changed area, the fix starts again with one more ring.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    defect : MeshDefect
        Entry of :py:func:`check_mesh` to fix.
    max_rings : int, optional
        Widest cut around the problem, by default 4.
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

    attempts = []
    for rings in range(0 if defect.kind == "hole" else 1, max_rings + 1):
        new_vs, new_fs, area = _attempt(vertices, faces, seed, rings)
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


def _attempt(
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


def _left(
    vertices: np.ndarray, faces: np.ndarray, area: np.ndarray, max_hole_fraction: float
) -> tuple[int, list[MeshDefect]]:
    """Count the problems in ``area`` and return the check of the mesh."""
    if len(faces) == 0:
        return 0, []
    found = _group(vertices, faces, *_problems(vertices, faces, max_hole_fraction))
    count = sum(bool(area[d.vertices].any()) for d in found)
    edges, angles = _interior_angles(vertices, faces)
    folded = edges[angles < _FOLD_DEGREES]
    return count + int(area[folded].all(axis=1).any()), found
