"""
Cut pieces out of a mesh for fixing and stitch the fixed pieces back.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from ..utils import remove_faces
from .check import MeshDefect, _face_areas, _hole_areas, _mask

if TYPE_CHECKING:
    import scipy.sparse
    import scipy.spatial

__all__ = []


class _Lookup(NamedTuple):
    """Whole-mesh structures built once and shared by every piece."""

    vertices: np.ndarray
    faces: np.ndarray
    vertex_faces: "scipy.sparse.csr_matrix"
    low: np.ndarray
    high: np.ndarray
    tree: "scipy.spatial.cKDTree"
    reach: float
    uses: np.ndarray
    face_area: np.ndarray
    hole_area: np.ndarray


class _Piece(NamedTuple):
    """Faces near a problem, renumbered into a small mesh of their own.

    ``faces`` indexes the mesh's faces, ``kept`` gives the mesh vertex of each
    piece vertex, and ``edge`` and ``seed`` are piece vertices: those shared
    with faces outside the piece, and the problem's.
    """

    faces: np.ndarray
    kept: np.ndarray
    edge: np.ndarray
    seed: np.ndarray
    vertices: np.ndarray
    triangles: np.ndarray


def _lookup(
    vertices: np.ndarray, faces: np.ndarray, max_hole_fraction: float = 0.15
) -> _Lookup:
    from scipy.sparse import csr_matrix
    from scipy.spatial import cKDTree

    n, m = len(vertices), len(faces)
    vertex_faces = csr_matrix(
        (np.ones(3 * m, dtype=np.int8), (faces.ravel(), np.repeat(np.arange(m), 3))),
        shape=(n, m),
    )
    corners = vertices[faces]
    low, high = corners.min(axis=1), corners.max(axis=1)
    reach = float(np.linalg.norm(high - low, axis=1).max(initial=0.0)) / 2
    tree = cKDTree(0.5 * (low + high), balanced_tree=False, compact_nodes=False)
    face_area = _face_areas(vertices, faces)
    return _Lookup(
        vertices,
        faces,
        vertex_faces,
        low,
        high,
        tree,
        reach,
        np.bincount(faces.ravel(), minlength=n),
        face_area,
        _hole_areas(vertices, faces, face_area, max_hole_fraction),
    )


def _cut(lookup: _Lookup, seed: np.ndarray, rings: int) -> _Piece:
    """Cut out every face whose box overlaps the box of ``rings`` around ``seed``.

    Taking faces by box keeps nearby sheets that a patch could cross.
    """
    reached = np.unique(seed)
    frontier = reached
    for _ in range(rings):
        grown = np.unique(lookup.faces[lookup.vertex_faces[frontier].indices])
        frontier = np.setdiff1d(grown, reached, assume_unique=True)
        if len(frontier) == 0:
            break
        reached = np.union1d(reached, frontier)

    low = lookup.vertices[reached].min(axis=0)
    high = lookup.vertices[reached].max(axis=0)
    radius = float(np.linalg.norm(high - low)) / 2 + lookup.reach
    near = np.sort(lookup.tree.query_ball_point(0.5 * (low + high), radius))
    near = near[
        (lookup.low[near] <= high).all(axis=1) & (lookup.high[near] >= low).all(axis=1)
    ]

    kept, local = np.unique(lookup.faces[near], return_inverse=True)
    local = local.reshape(-1, 3)
    uses = np.bincount(local.ravel(), minlength=len(kept))
    return _Piece(
        near,
        kept,
        np.flatnonzero(uses < lookup.uses[kept]),
        np.searchsorted(kept, seed),
        lookup.vertices[kept],
        local,
    )


def _stitch(
    vertices: np.ndarray,
    faces: np.ndarray,
    defects: list[MeshDefect],
    fixes: list[tuple],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[MeshDefect], np.ndarray]:
    """Put fixed pieces back into the mesh and update its check.

    Parameters
    ----------
    vertices, faces : np.ndarray
        The mesh the pieces were cut from.
    defects : list of MeshDefect
        Its check.
    fixes : list of tuple
        Pieces that share no vertex, each with its new vertices and faces,
        changed area, the piece vertex each new vertex came from (-1 for an
        added one) and the check of the fixed piece.

    Returns
    -------
    tuple
        New vertices and faces, the changed vertices, the new check, and the
        new index of each old vertex followed by each added one (-1 when it
        is gone).
    """
    n = len(vertices)
    remove = np.zeros(len(faces), dtype=bool)
    added, moved, positions, patches, indices = [], [], [], [], []
    count = n
    for piece, new_vs, new_fs, area, origin, _ in fixes:
        remove[piece.faces] = True
        index = np.where(origin < 0, -1, piece.kept[origin])
        fresh = index < 0
        index[fresh] = count + np.arange(fresh.sum())
        count += int(fresh.sum())
        added.append(new_vs[fresh])
        moved.append(index[~fresh])
        positions.append(new_vs[~fresh])
        patches.append(index[new_fs])
        indices.append(index)

    out_vs = np.vstack([vertices, *added])
    if moved:
        out_vs[np.concatenate(moved)] = np.concatenate(positions)
    out_fs = np.vstack([faces[~remove], *patches])
    out_vs, out_fs, used = remove_faces(out_vs, out_fs, np.zeros(len(out_fs), bool))
    remap = np.full(count, -1, dtype=np.int64)
    remap[used] = np.arange(len(used))

    interior = np.zeros(n, dtype=bool)
    affected = np.zeros(n, dtype=bool)
    changed, new, rest = [], [], []
    for (piece, _, _, area, origin, local), index in zip(fixes, indices):
        interior[piece.kept] = True
        interior[piece.kept[piece.edge]] = False
        affected[piece.kept] = True
        affected[piece.kept[piece.edge]] = False
        affected[index[(origin >= 0) & ~area]] = False
        changed.append(remap[index[area]])
        for d in local:
            entry = MeshDefect(d.kind, remap[index[d.vertices]])
            (new if area[d.vertices].any() else rest).append(entry)

    claimed = _union(len(out_vs), new)
    # Entries reaching outside a piece are only partly seen inside it.
    carried = [
        MeshDefect(d.kind, remap[d.vertices])
        for d in defects
        if not interior[d.vertices].all()
        and not affected[d.vertices].any()
        and not claimed[remap[d.vertices]].any()
    ]
    claimed |= _union(len(out_vs), carried)
    found = new + carried + [d for d in rest if not claimed[d.vertices].any()]
    found.sort(key=lambda d: d.kind == "hole")
    return out_vs, out_fs, np.concatenate(changed), found, remap


def _union(n: int, entries: list[MeshDefect]) -> np.ndarray:
    """Mask of the vertices of ``entries``."""
    return _mask(
        n, np.concatenate([d.vertices for d in entries] + [np.zeros(0, np.int64)])
    )
