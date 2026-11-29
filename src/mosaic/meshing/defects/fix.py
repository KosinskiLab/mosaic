"""
Fix a mesh problem: remove its badly shaped area, then fill the opening.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Callable
from functools import partial
from typing import NamedTuple

import numpy as np

from ..repair import fill_loop, get_ring_vertices
from ..utils import remove_faces
from .check import (
    MeshDefect,
    _check,
    _crossing_vertices,
    _face_areas,
    _mask,
    check_mesh,
)
from .pieces import _cut, _Lookup, _lookup, _Piece, _stitch

__all__ = ["FixResult", "fix_all", "fix_defect"]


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
    defects: list[MeshDefect] | None = None,
    max_rings: int = 4,
    margin: int = 6,
) -> FixResult | None:
    """Fix one problem of a mesh, topology before geometry.

    This works on the faces near the problem and stitches the result back.
    Crossing triangles are first relaxed towards their neighbours, which
    keeps the faces, then relaxed and remeshed in place. Tiny triangles are
    remeshed in place together with two rings around them. Any other badly
    shaped area, and tiny triangles or a self-intersection these steps cannot
    undo, is removed with one ring of faces around it and the opening is
    filled; a hole is filled without cutting. While problems are left
    in the changed area, the fix starts again with one more ring.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    defect : MeshDefect
        Entry of :py:func:`check_mesh` to fix.
    defects : list of MeshDefect, optional
        The mesh's current check, whose entries away from the fix carry
        over. Without it the whole fixed mesh is checked again.
    max_rings : int, optional
        Widest area around the problem, by default 4.
    margin : int, optional
        Rings between that area and the edge of the faces worked on, by
        default 6, which covers fairing and widening around pinches.

    Returns
    -------
    FixResult or None
        The fixed mesh, or None when no attempt left fewer problems.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    lookup = _lookup(vertices, faces)
    piece = _cut(
        lookup, np.asarray(defect.vertices, dtype=np.int64), max_rings + margin
    )
    fixed = _repair(lookup, piece, defect.kind, max_rings)
    if fixed is None:
        return None
    fix, outcome = fixed
    out_vs, out_fs, changed, found, _ = _stitch(
        vertices, faces, [] if defects is None else defects, [(piece, *fix)]
    )
    if defects is None:
        found = check_mesh(out_vs, out_fs)
    return FixResult(out_vs, out_fs, changed, outcome, found)


def fix_all(
    vertices: np.ndarray,
    faces: np.ndarray,
    defects: list[MeshDefect],
    kinds: set[str],
    max_rings: int = 4,
    margin: int = 6,
    max_rounds: int = 50,
    progress: Callable[[int, int], object] | None = None,
) -> FixResult | None:
    """Fix every entry of the given kinds, each as :py:func:`fix_defect` would.

    Entries whose pieces share no vertex are fixed in one round and stitched
    back together; the others wait for a later round on the updated mesh.
    An entry that cannot be fixed is tried once and stays in the check, which
    is run on the whole fixed mesh at the end.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    defects : list of MeshDefect
        The mesh's current check.
    kinds : set of str
        Kinds of entry to fix.
    max_rings, margin : int, optional
        As for :py:func:`fix_defect`.
    max_rounds : int, optional
        Rounds before giving up on entries that fixes keep creating, by
        default 50.
    progress : callable, optional
        Called with the number of entries tried and the number to try.

    Returns
    -------
    FixResult or None
        The fixed mesh, ``"fixed"`` when no entry of ``kinds`` is left, or
        None when nothing could be fixed.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    total = sum(d.kind in kinds for d in defects)
    tried = set()
    changed = None
    for _ in range(max_rounds):
        todo = [
            d for d in defects if d.kind in kinds and _key(vertices, d) not in tried
        ]
        if not todo:
            break
        lookup = _lookup(vertices, faces)
        claimed = np.zeros(len(vertices), dtype=bool)
        fixes = []
        for defect in todo:
            piece = _cut(lookup, defect.vertices, max_rings + margin)
            if claimed[piece.kept].any():
                continue
            tried.add(_key(vertices, defect))
            fixed = _repair(lookup, piece, defect.kind, max_rings)
            if fixed is not None:
                claimed[piece.kept] = True
                fixes.append((piece, *fixed[0]))
            if progress is not None:
                progress(len(tried), max(total, len(tried)))
        if not fixes:
            continue
        vertices, faces, new, defects, remap = _stitch(vertices, faces, defects, fixes)
        if changed is not None:
            changed = remap[changed]
            new = np.concatenate([changed[changed >= 0], new])
        changed = new
    if changed is None:
        return None
    # Many fixes move the mean face area that "tiny" is measured against.
    defects = check_mesh(vertices, faces)
    outcome = "improved" if any(d.kind in kinds for d in defects) else "fixed"
    return FixResult(vertices, faces, changed, outcome, defects)


def _key(vertices: np.ndarray, defect: MeshDefect) -> tuple[str, bytes]:
    """Identify an entry across rounds, which renumber vertices but keep order."""
    return defect.kind, vertices[np.sort(defect.vertices)].tobytes()


def _repair(
    lookup: _Lookup, piece: _Piece, kind: str, max_rings: int
) -> tuple[tuple, str] | None:
    """Fix a piece and return what :py:func:`_stitch` takes, and the outcome."""
    rest = (
        float(lookup.face_area.sum() - lookup.face_area[piece.faces].sum()),
        len(lookup.faces) - len(piece.faces),
    )
    hole_area = float(lookup.hole_area[piece.kept[piece.seed[0]]])
    fixed = _fix_piece(
        piece.vertices,
        piece.triangles,
        piece.seed,
        kind,
        max_rings,
        hole_area,
        rest,
        piece.edge,
    )
    if fixed is None or not np.isin(piece.edge, fixed[3]).all():
        return None
    new_vs, new_fs, area, origin, outcome, found = fixed
    return (new_vs, new_fs, area, origin, found), outcome


def _fix_piece(
    vertices: np.ndarray,
    faces: np.ndarray,
    seed: np.ndarray,
    kind: str,
    max_rings: int,
    hole_area: float,
    rest: tuple[float, int],
    edge: np.ndarray,
) -> (
    tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str, list[MeshDefect]] | None
):
    """Try the repairs for ``kind`` and keep the best result.

    Each repair returns the new vertices and faces, the changed area, and the
    input vertex each new vertex came from, -1 for an added one. ``rest`` is
    the area and number of the faces outside the piece, ``edge`` the
    vertices it shares with them.
    """
    around = _mask(len(vertices), get_ring_vertices(vertices, faces, seed, 1))
    cut = _mask(len(vertices), edge)
    before, _ = _left(vertices, faces, around, hole_area, rest, cut)

    first = 0 if kind == "hole" else 1
    steps = [(_cut_and_fill, rings) for rings in range(first, max_rings + 1)]
    if kind == "twisted":
        # Fairing the surface around the cut squashes healthy triangles there.
        unfaired = partial(_cut_and_fill, n_ring=0)
        steps = [
            (attempt, rings)
            for rings in range(first, max_rings + 1)
            for attempt in (unfaired, _fill_and_remesh)
        ]
    if kind == "tiny":
        remesh = [(_remesh_around, rings) for rings in range(2, max_rings + 1)]
        steps = remesh + steps
    if kind == "self":
        relax = [(_relax_crossings, count) for count in range(1, 4)]
        tidy = [(_relax_and_remesh, count) for count in range(1, 4)]
        steps = relax + tidy + steps

    attempts = []
    for attempt, size in steps:
        try:
            new_vs, new_fs, area, origin = attempt(vertices, faces, seed, size)
        except ValueError:
            continue
        if not np.isfinite(new_vs).all():
            continue
        cut = np.isin(origin, edge)
        count, found = _left(new_vs, new_fs, area, hole_area, rest, cut)
        if count == 0:
            return new_vs, new_fs, area, origin, "fixed", found
        attempts.append((count, new_vs, new_fs, area, origin, found))
    if not attempts:
        return None
    count, *best = min(attempts, key=lambda a: a[0])
    if count < before:
        return *best[:4], "improved", best[4]
    return None


def _cut_and_fill(
    vertices: np.ndarray,
    faces: np.ndarray,
    seed: np.ndarray,
    rings: int,
    *,
    n_ring: int = 2,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Cut ``rings`` rings around ``seed`` and fill the openings inside.

    ``n_ring`` rings of existing vertices around each fill are faired with it.
    """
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
        return new_vs, new_fs, new_area, kept

    for loop in igl.boundary_loop_all(new_fs):
        if not new_area[loop].all():
            continue
        filled = fill_loop(new_vs, new_fs, np.asarray(loop), n_ring=n_ring)
        if filled is None:
            continue
        added = len(filled[0]) - len(new_vs)
        new_vs, new_fs = filled
        new_area = np.concatenate([new_area, np.ones(added, dtype=bool)])
        kept = np.concatenate([kept, np.full(added, -1)])
    return new_vs, new_fs, new_area, kept


def _relax_crossings(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, steps: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Move the vertices of crossing triangles halfway to their neighbours."""
    import scipy.sparse

    n = len(vertices)
    near = _mask(n, get_ring_vertices(vertices, faces, seed, 1))
    free = np.flatnonzero(_crossing_vertices(vertices, faces[near[faces].all(axis=1)]))
    if len(free) == 0:
        raise ValueError("No crossing triangles near the defect")

    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    adjacency = scipy.sparse.coo_matrix(
        (np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n)
    ).tocsr()
    adjacency = ((adjacency + adjacency.T) > 0).astype(np.float64)[free]
    degree = np.asarray(adjacency.sum(axis=1))

    out = vertices.copy()
    for _ in range(steps):
        out[free] = 0.5 * (out[free] + (adjacency @ out) / degree)
    return out, faces, _mask(n, np.union1d(seed, free)), np.arange(n)


def _relax_and_remesh(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, steps: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Relax crossing triangles, then remesh the area around them."""
    relaxed, faces, area, _ = _relax_crossings(vertices, faces, seed, steps)
    return _remesh_around(relaxed, faces, np.flatnonzero(area), 2)


def _fill_and_remesh(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, rings: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Cut and fill without fairing, then remesh one ring around the fill."""
    new_vs, new_fs, area, origin = _cut_and_fill(vertices, faces, seed, rings, n_ring=0)
    added = np.flatnonzero(origin < 0)
    if len(new_fs) == 0 or len(added) == 0:
        return new_vs, new_fs, area, origin
    out_vs, out_fs, out_area, out_origin = _remesh_around(new_vs, new_fs, added, 1)
    kept = out_origin >= 0
    out_area[kept] |= area[out_origin[kept]]
    out_origin[kept] = origin[out_origin[kept]]
    return out_vs, out_fs, out_area, out_origin


def _remesh_around(
    vertices: np.ndarray, faces: np.ndarray, seed: np.ndarray, rings: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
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
    return out_vs, out_fs, out_area[kept], np.where(kept < n, kept, -1)


def _left(
    vertices: np.ndarray,
    faces: np.ndarray,
    area: np.ndarray,
    hole_area: float,
    rest: tuple[float, int],
    cut: np.ndarray,
) -> tuple[int, list[MeshDefect]]:
    """Count the problems in ``area`` and return the check of the piece."""
    total = rest[0] + _face_areas(vertices, faces).sum()
    tiny_area = 0.1 * float(total) / (rest[1] + len(faces))
    holes = np.full(len(vertices), hole_area)
    found = _check(vertices, faces, holes, tiny_area, ignore=cut)
    return sum(bool(area[d.vertices].any()) for d in found), found
