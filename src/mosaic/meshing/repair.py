"""
Utilities for repair of triangular meshes.

Hole filling and Leipa triangulation were adapted from
https://github.com/kentechx/hole-filling and are distributed under
MIT license. This origin is indicated as reference for the
respective functions.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Sequence

import igl
import numpy as np
import scipy.sparse

from .utils import _orientation_conflicts, remove_faces

_epsilon = 1e-16

__all__ = [
    "bridge_boundaries",
    "close_holes",
    "fair_mesh",
    "fill_loop",
    "get_ring_vertices",
    "triangulation_refine_leipa",
]


def _close_hole(vs: np.ndarray, fs: np.ndarray, hole_vids: Sequence[int]) -> np.ndarray:
    """Close a mesh hole by recursively splitting it along short chords.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    hole_vids : ndarray, shape (K,)
        Boundary vertex indices.

    Returns
    -------
    ndarray, shape (L, 3)
        Face indices of mesh with the hole closed.

    References
    ----------
    .. [1] Code adapted from https://github.com/kentechx/hole-filling
    """
    hole_vids = np.array(hole_vids)
    if len(hole_vids) < 3:
        return fs.copy()

    if len(hole_vids) == 3:
        # fill one triangle
        out_fs = np.concatenate([fs, hole_vids[::-1][None]], axis=0)
        return out_fs

    n = len(vs)
    edges = np.sort(
        np.concatenate([fs[:, [0, 1]], fs[:, [1, 2]], fs[:, [2, 0]]]), axis=1
    )
    edges = edges[np.isin(edges, hole_vids).all(axis=1)]
    existing = np.unique(edges[:, 0] * n + edges[:, 1])

    # heuristically divide the hole
    queue = [hole_vids[::-1]]
    out_fs = []
    while len(queue) > 0:
        cur_vids = queue.pop(0)
        if len(cur_vids) == 3:
            out_fs.append(cur_vids)
            continue

        # current hole
        hole_edge_len = np.linalg.norm(vs[np.roll(cur_vids, -1)] - vs[cur_vids], axis=1)
        hole_len = np.sum(hole_edge_len)
        min_concave_degree = np.inf
        tar_i, tar_j = -1, -1
        k = len(cur_vids)
        offsets = np.arange(k)
        for i in range(k):
            eu_dists = np.linalg.norm(vs[cur_vids[i]] - vs[cur_vids], axis=1)
            keys = np.minimum(cur_vids[i], cur_vids) * n + np.maximum(
                cur_vids[i], cur_vids
            )
            eu_dists[np.isin(keys, existing)] = np.inf

            geo_dists = np.roll(np.roll(hole_edge_len, -i).cumsum(), i)
            geo_dists = np.roll(np.minimum(geo_dists, hole_len - geo_dists), 1)
            concave_degree = eu_dists / (geo_dists**2 + _epsilon)

            gap = np.minimum((offsets - i) % k, (i - offsets) % k)
            candidates = np.flatnonzero((gap > 1) & np.isfinite(concave_degree))
            if len(candidates) == 0:
                continue
            j = candidates[np.argmin(concave_degree[candidates])]

            if concave_degree[j] < min_concave_degree:
                min_concave_degree = concave_degree[j]
                tar_i, tar_j = min(i, j), max(i, j)

        if tar_i < 0:
            continue
        queue.append(cur_vids[tar_i : tar_j + 1])
        queue.append(np.concatenate([cur_vids[tar_j:], cur_vids[: tar_i + 1]]))

    if not out_fs:
        return fs.copy()
    return np.concatenate([fs, np.array(out_fs)], axis=0)


def _orient_consistently(fs: np.ndarray) -> np.ndarray:
    """Make face winding agree within each connected piece of the mesh."""
    fs = np.asarray(fs, dtype=np.int64)
    if len(fs) == 0:
        # bfs_orient segfaults on a mesh without faces.
        return fs
    if _orientation_conflicts(fs) == 0:
        return fs
    oriented, comp = igl.bfs_orient(fs)
    # bfs_orient follows each component's first face, which may be the flipped one.
    reversed_faces = (oriented != fs).any(axis=1)
    inverted = np.bincount(comp, weights=reversed_faces) > np.bincount(comp) / 2
    oriented[inverted[comp]] = oriented[inverted[comp], ::-1]
    # On a non-orientable surface the seam can end up longer than before.
    if _orientation_conflicts(oriented) <= _orientation_conflicts(fs):
        return oriented
    return fs


def close_holes(
    vs: np.ndarray, fs: np.ndarray, hole_len_thr: float = 10000.0
) -> np.ndarray:
    """Close mesh holes with perimeter length below threshold.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    hole_len_thr : float, optional
        Maximum perimeter length of holes to close. Default is 10000.0.

    Returns
    -------
    ndarray, shape (K, 3)
        Face indices of mesh with holes closed.

    References
    ----------
    .. [1] Code adapted from https://github.com/kentechx/hole-filling
    """
    # boundary_loop_all follows oriented edges and fragments holes next to a
    # flipped face.
    out_fs = _orient_consistently(fs)
    # boundary_loop_all breaks holes that touch at a vertex into fragments;
    # once the first is filled, a second pass sees the other as a clean loop.
    for _ in range(2):
        for b in igl.boundary_loop_all(out_fs):
            if len(b) < 3:
                continue
            b = np.asarray(b)
            perimeter = np.linalg.norm(vs[np.roll(b, -1)] - vs[b], axis=1).sum()
            if hole_len_thr is not None and perimeter > hole_len_thr:
                continue
            out_fs = _close_hole(vs, out_fs, b)
    return out_fs


def bridge_boundaries(vs: np.ndarray, fs: np.ndarray, alpha: float) -> np.ndarray:
    """Close mesh topology by bridging boundary vertices via an alpha shape.

    Unlike Liepa hole filling, which triangulates a single boundary loop,
    this computes an alpha shape over all boundary vertices and appends
    its faces to the input mesh. Can connect disjoint components and
    bridge multiple loops simultaneously.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    alpha : float
        Alpha-shape parameter. Same units as
        :class:`~mosaic.parametrization.AlphaShape`.

    Returns
    -------
    ndarray, shape (K, 3)
        Face indices with bridging faces appended.
    """
    from scipy.spatial import cKDTree

    from ..parametrization import AlphaShape

    fs = np.asarray(fs, dtype=np.int64)
    if len(fs) == 0 or alpha <= 0:
        return fs.copy()

    boundary_edges = np.sort(igl.boundary_facets(fs)[0], axis=1)
    if len(boundary_edges) == 0:
        return fs.copy()
    boundary_vids = np.unique(boundary_edges)

    boundary_vs = vs[boundary_vids].astype(np.float64)

    try:
        alpha_mesh = AlphaShape.fit(boundary_vs, alpha=alpha).mesh
    except Exception:
        return fs.copy()

    a_vs = np.asarray(alpha_mesh.vertices, dtype=np.float64)
    a_fs = np.asarray(alpha_mesh.triangles, dtype=np.int64)
    if len(a_fs) == 0:
        return fs.copy()

    # open3d drops unreferenced vertices during cleanup, so map back by
    # proximity -- alpha shape does not move input points.
    tree = cKDTree(boundary_vs)
    _, local = tree.query(a_vs, k=1)
    mapped = boundary_vids[local][a_fs]

    # A bridging face must touch an existing boundary edge -- this discards
    # the opposite hemisphere of the alpha shape and any interior duplicates.
    be_set = {tuple(e) for e in boundary_edges.tolist()}
    e1 = np.sort(mapped[:, [0, 1]], axis=1).tolist()
    e2 = np.sort(mapped[:, [1, 2]], axis=1).tolist()
    e3 = np.sort(mapped[:, [2, 0]], axis=1).tolist()
    touches = np.array(
        [
            tuple(a) in be_set or tuple(b) in be_set or tuple(c) in be_set
            for a, b, c in zip(e1, e2, e3)
        ]
    )

    new_faces = mapped[touches]
    if len(new_faces) == 0:
        return fs.copy()

    return np.concatenate([fs, new_faces.astype(fs.dtype)], axis=0)


def get_mollified_edge_length(
    vs: np.ndarray, fs: np.ndarray, mollify_factor: float = 1e-5
) -> np.ndarray:
    """Calculate mollified edge lengths of mesh faces.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    mollify_factor : float, optional
        Factor controlling edge length smoothing. Default is 1e-5.

    Returns
    -------
    ndarray, shape (M, 3)
        Mollified edge lengths for each face triangle.

    References
    ----------
    .. [1] Code adapted from https://github.com/kentechx/hole-filling
    """
    lin = igl.edge_lengths(vs, fs)
    if mollify_factor == 0:
        return lin
    delta = mollify_factor * np.mean(lin)
    eps = np.maximum(0, delta - lin[:, 0] - lin[:, 1] + lin[:, 2])
    eps = np.maximum(eps, delta - lin[:, 0] - lin[:, 2] + lin[:, 1])
    eps = np.maximum(eps, delta - lin[:, 1] - lin[:, 2] + lin[:, 0])
    eps = eps.max()
    lin += eps
    return lin


def get_ring_vertices(
    V: np.ndarray, F: np.ndarray, query_vertices: np.ndarray | Sequence[int], n: int = 1
) -> np.ndarray:
    """Return the vertices within ``n`` rings of ``query_vertices``.

    Parameters
    ----------
    V : np.ndarray
        Vertex coordinates, shape (N, 3).
    F : np.ndarray
        Triangles, shape (M, 3).
    query_vertices : np.ndarray or sequence of int
        Vertices to grow from.
    n : int, optional
        Number of rings, by default 1.

    Returns
    -------
    np.ndarray
        Sorted indices of the query vertices and their ``n``-ring neighbours.
    """
    mask = np.zeros(len(V), dtype=bool)
    mask[np.asarray(query_vertices, dtype=np.int64)] = True
    for _ in range(n):
        mask[np.unique(F[mask[F].any(axis=1)])] = True
    return np.flatnonzero(mask)


def fill_loop(
    vertices: np.ndarray,
    faces: np.ndarray,
    loop: np.ndarray,
    density_factor: float = float(np.sqrt(2)),
    n_ring: int = 2,
    smoothness: float = 1.0,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Close one boundary loop, refine the new faces and fair them.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    loop : np.ndarray
        Vertex indices of the boundary loop to close.
    density_factor : float, optional
        Refinement density of the new faces, by default sqrt(2).
    n_ring : int, optional
        Rings around the new vertices that fairing may move, by default 2.
    smoothness : float, optional
        Fairing smoothness, by default 1.0.

    Returns
    -------
    tuple of np.ndarray or None
        New vertices and faces, or None when the loop could not be closed.
    """
    n_faces = len(faces)
    closed = _close_hole(vertices, faces.copy(), np.asarray(loop, dtype=np.int64))
    if len(closed) == n_faces:
        return None
    new_vs, new_fs, _ = triangulation_refine_leipa(
        vertices, closed, np.arange(n_faces, len(closed)), density_factor
    )
    new_vids = np.arange(len(vertices), len(new_vs))
    if len(new_vids):
        faired = fair_mesh(
            new_vs, new_fs, new_vids, smoothness=smoothness, n_ring=n_ring
        )
        # A singular fairing solve returns NaN; the unfaired patch still closes.
        if np.isfinite(faired).all():
            new_vs = faired
    return new_vs, new_fs


def _fair_mesh(
    vs: np.ndarray,
    fs: np.ndarray,
    vids: np.ndarray,
    smoothness: float = 1.0,
    curvature_weight: float = 0.0,
):
    """
    Minimizes polyharmonic energy of a mesh at vids.

    Smoothness controls the biharmonic term (k=2, ``Q2 = L^T M^{-1} L``),
    which minimizes total mean curvature squared ``∫(2H)² dA`` and
    produces C1-continuous surfaces.

    Curvature weight adds the triharmonic term (k=3,
    ``Q3 = L^T M^{-1} Q2``), which minimizes the gradient of mean
    curvature ``∫|∇H|² dA``. This propagates curvature from the
    boundary into the free region, producing C2-continuous surfaces.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    vids : ndarray (k)
        Vertices to optimize.
    smoothness : float, optional
        Weight for the biharmonic energy (k=2). Controls the balance
        between position anchoring and curvature minimization.
        0 = vertices stay in place, 1 = full smoothing. Default 1.0.
    curvature_weight : float, optional
        Weight for the triharmonic energy (k=3). Propagates curvature
        from the boundary into the free region. Acts independently
        of smoothness. Default 0.0.
    """
    L, M = _robust_laplacian(vs, fs)
    m_diag = M.diagonal()
    m_diag = np.where(m_diag > _epsilon, m_diag, _epsilon)
    M_inv = scipy.sparse.diags(1.0 / m_diag)
    Q2 = L.T @ M_inv @ L

    n = len(vs)
    smoothness = np.clip(smoothness, _epsilon, 1.0 - _epsilon)

    free = np.zeros(n)
    free[vids] = 1.0

    W_smooth = scipy.sparse.diags(free * smoothness)
    W_anchor = scipy.sparse.diags(free * (1.0 - smoothness) + 1.0 - free)
    Q = W_smooth @ Q2 + W_anchor @ M + _epsilon * scipy.sparse.eye(n)

    if curvature_weight != 0:
        Q3 = L.T @ M_inv @ Q2
        W_curv = scipy.sparse.diags(free * curvature_weight)
        Q = Q + W_curv @ Q3

    out_vs = np.zeros_like(vs)
    B = (W_anchor @ M + _epsilon * scipy.sparse.eye(n)) @ vs
    for axis in range(3):
        out_vs[:, axis] = scipy.sparse.linalg.spsolve(Q, B[:, axis])
    return out_vs


def fair_mesh(
    vs: np.ndarray,
    fs: np.ndarray,
    vids: np.ndarray,
    smoothness: float = 1.0,
    curvature_weight: float = 0.0,
    pressure: float = 0.0,
    n_ring: int = 0,
    support_rings: int = 3,
    **kwargs,
):
    """
    Minimizes vertex displacement and polyharmonic energy of a mesh at vids.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    vids : ndarray (k)
        Vertices to optimize.
    smoothness : float, optional
        Controls the balance between position anchoring and curvature
        minimization. 0 = vertices stay in place, 1 = full curvature
        minimization. Default 1.0.
    curvature_weight : float, optional
        Weight for triharmonic (higher-order smoothing) energy. Acts
        independently of smoothness. Default 0.0.
    pressure : float, optional
        Normal displacement applied to free vertices before fairing.
        Positive values expand outward, negative values contract.
        Units match the input coordinate system. Default 0.0.
    n_ring : int, optional
        n_ring vertices around vids to consider for fairing. Default 0.
    support_rings : int, optional
        Rings of fixed vertices around the faired ones the solve includes.
        Three reproduce the solve over the whole mesh. Default 3.
    """
    if smoothness == 0 and curvature_weight == 0 and pressure == 0:
        return vs

    original = np.asarray(vs, dtype=np.float64)
    vs = original.copy()
    vids = np.asarray(vids)
    if n_ring > 0:
        vids = np.asarray(list(get_ring_vertices(vs, fs, vids, n=n_ring)))

    vs_center = np.mean(vs, axis=0)
    vs = vs - vs_center

    vs_scale = np.std(vs)
    vs_scale = np.where(np.abs(vs_scale) <= 1e-6, 1, vs_scale)
    vs = vs / vs_scale

    # Vertices outside vids only anchor the solve, so a region around vids
    # gives the same result; a singular spot elsewhere then cannot spread.
    support = get_ring_vertices(vs, fs, vids, support_rings)
    near = np.isin(fs, support).any(axis=1)
    sub_vs, sub_fs, kept = remove_faces(vs, fs, ~near)
    sub_vids = np.searchsorted(kept, vids)

    fair_kwargs = {"smoothness": smoothness, "curvature_weight": curvature_weight}
    out_sub = _fair_mesh(sub_vs, sub_fs, sub_vids, **fair_kwargs)

    # Two step to avoid degenerate normal vectors of inferred vertices
    if pressure != 0:
        normals = igl.per_vertex_normals(out_sub * vs_scale + vs_center, sub_fs)
        out_sub[sub_vids] += (pressure / vs_scale) * normals[sub_vids]
        out_sub = _fair_mesh(out_sub, sub_fs, sub_vids, **fair_kwargs)

    out_vs = original.copy()
    out_vs[vids] = out_sub[sub_vids] * vs_scale + vs_center
    return out_vs


def triangulation_refine_leipa(
    vs: np.ndarray, fs: np.ndarray, fids: np.ndarray, density_factor: float = np.sqrt(2)
):
    """
    Refine triangles using barycentric subdivision and Delaunay triangulation
    using Liepa's hole filling algorithm [1].

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    fids : ndarray, shape (K,)
        Indices of faces to refine.
    density_factor : float, optional
        Controls subdivision density. Default is sqrt(2).

    Returns
    -------
    out_vs : ndarray, shape (N+P, 3)
        Output vertices, with new vertices appended.
    out_fs : ndarray, shape (M+Q, 3)
        Output faces, with new faces appended.
    FI : ndarray, shape (M,)
        Maps original face indices to refined face indices.
        FI[i] = -1 indicates face i was deleted.

    References
    ----------
    .. [1] Code adapted from https://github.com/kentechx/hole-filling.
    .. [2] Liepa, P. "Filling holes in meshes." (2003)
    """
    out_vs = np.copy(vs)
    out_fs = np.copy(fs)

    if fids is None or len(fids) == 0:
        return out_vs, out_fs, np.arange(len(fs))

    # initialize sigma
    edges = igl.edges(
        np.delete(out_fs, fids, axis=0)
    )  # calculate the edge length without faces to be refined
    edges = np.concatenate([edges, edges[:, [1, 0]]], axis=0)
    edge_lengths = np.linalg.norm(out_vs[edges[:, 0]] - out_vs[edges[:, 1]], axis=-1)
    edge_length_vids = edges[:, 0]
    v_degrees = np.bincount(edge_length_vids, minlength=len(out_vs))
    v_sigma = np.zeros(len(out_vs))
    v_sigma[v_degrees > 0] = (
        np.bincount(edge_length_vids, weights=edge_lengths, minlength=len(out_vs))[
            v_degrees > 0
        ]
        / v_degrees[v_degrees > 0]
    )
    if np.any(v_sigma == 0):
        v_sigma[v_sigma == 0] = np.median(v_sigma[v_sigma != 0])

    all_sel_fids = np.copy(fids)
    for _ in range(100):
        # calculate sigma of face centers
        vc_sigma = v_sigma[out_fs].mean(axis=1)  # nf

        # check edge length
        s = density_factor * np.linalg.norm(
            out_vs[out_fs[all_sel_fids]].mean(1, keepdims=True)
            - out_vs[out_fs[all_sel_fids]],
            axis=-1,
        )
        cond = np.all(
            np.logical_and(
                s > vc_sigma[all_sel_fids, None], s > v_sigma[out_fs[all_sel_fids]]
            ),
            axis=1,
        )
        sel_fids = all_sel_fids[cond]  # need to subdivide

        if len(sel_fids) == 0:
            break

        out_vs, added_fs = igl.false_barycentric_subdivision(out_vs, out_fs[sel_fids])

        # update v_sigma after subdivision
        v_sigma = np.concatenate([v_sigma, vc_sigma[sel_fids]], axis=0)
        assert len(v_sigma) == len(out_vs)

        # delete old faces from out_fs and all_sel_fids
        out_fs[sel_fids] = -1
        all_sel_fids = np.setdiff1d(all_sel_fids, sel_fids)

        # add new vertices, faces & update selection
        out_fs = np.concatenate([out_fs, added_fs], axis=0)
        sel_fids = np.arange(len(out_fs) - len(added_fs), len(out_fs))
        all_sel_fids = np.concatenate([all_sel_fids, sel_fids], axis=0)

        edge_length = get_mollified_edge_length(out_vs, out_fs[all_sel_fids])
        _, add_fs, *_ = igl.intrinsic_delaunay_triangulation(
            edge_length.astype("f8"), out_fs[all_sel_fids]
        )
        out_fs[all_sel_fids] = add_fs

    # update FI, remove deleted faces
    FI = np.arange(len(fs))
    FI[out_fs[: len(fs), 0] < 0] = -1
    idx = np.where(FI >= 0)[0]
    FI[idx] = np.arange(len(idx))
    out_fs = out_fs[out_fs[:, 0] >= 0]
    return out_vs, out_fs, FI


def _robust_laplacian(
    vs: np.ndarray, fs: np.ndarray, mollify_factor: float = 1e-5
) -> tuple[scipy.sparse.csc_matrix, scipy.sparse.csc_matrix]:
    """
    Get a laplacian with intrinsic Delaunay triangulation and intrinsic mollification.

    Parameters
    ----------
    vs : ndarray, shape (N, 3)
        Vertex coordinates.
    fs : ndarray, shape (M, 3)
        Face indices.
    mollify_factor : float, optional
        Factor controlling edge length smoothing. Default is 1e-5.

    Returns
    -------
    ndarray, shape (M, 3)
        Mollified edge lengths for each face triangle.

    References
    ----------
    .. [1] Code copied from https://github.com/kentechx/hole-filling
    .. [2] https://www.cs.cmu.edu/~kmcrane/Projects/NonmanifoldLaplace/NonmanifoldLaplace.pdf
    """
    lin = get_mollified_edge_length(vs, fs, mollify_factor).astype(np.float64)
    lin, fin, *_ = igl.intrinsic_delaunay_triangulation(lin, fs)
    L = igl.cotmatrix_intrinsic(lin, fin)
    M = igl.massmatrix_intrinsic(lin, fin, igl.MASSMATRIX_TYPE_VORONOI)
    return L, M
