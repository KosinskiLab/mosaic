"""
Vertex picking and triangle creation for the Connect tool.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
import vtk
from vtkmodules.util import numpy_support

__all__ = [
    "ConnectIndex",
    "ConnectPreview",
    "Connection",
    "add_connection",
    "boundary_edges",
    "connect_triangle",
    "face_pieces",
    "next_base_edge",
    "plan_triangle",
    "remove_connection",
    "snap_vertex",
]


def _directed_edges(faces: np.ndarray) -> np.ndarray:
    faces = np.asarray(faces)
    return np.concatenate(
        [faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0
    )


def boundary_edges(faces: np.ndarray) -> np.ndarray:
    """Return the edges used by exactly one triangle.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).

    Returns
    -------
    np.ndarray
        Boundary edges, shape (K, 2).
    """
    edges = _directed_edges(faces)
    if len(edges) == 0:
        return np.zeros((0, 2), dtype=np.int64)
    edges = np.sort(edges.astype(np.int64, copy=False), axis=1)
    # Row-wise unique is an order of magnitude slower than on scalar keys.
    n = int(edges.max()) + 1
    keys, counts = np.unique(edges[:, 0] * n + edges[:, 1], return_counts=True)
    keys = keys[counts == 1]
    return np.stack([keys // n, keys % n], axis=1)


def snap_vertex(
    vertices: np.ndarray,
    faces: np.ndarray,
    face: int,
    point: np.ndarray,
    boundary: np.ndarray,
    reach: float,
) -> int:
    """Return the vertex a click at ``point`` on ``face`` picks.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    face : int
        Triangle under the cursor, -1 for none.
    point : np.ndarray
        Cursor position on the surface.
    boundary : np.ndarray
        Boolean mask over the vertices marking boundary vertices.
    reach : float
        Distance within which a boundary vertex is preferred.

    Returns
    -------
    int
        Nearest boundary vertex within ``reach`` among the vertices of the
        triangles around ``face``, else the nearest vertex of ``face``, and
        -1 when there is no face.
    """
    if face < 0:
        return -1
    own = faces[face]
    near = np.unique(faces[np.isin(faces, own).any(axis=1)])
    near = near[boundary[near]]
    if len(near):
        dist = np.linalg.norm(vertices[near] - point, axis=1)
        if dist.min() <= reach:
            return int(near[dist.argmin()])
    return int(own[np.linalg.norm(vertices[own] - point, axis=1).argmin()])


@dataclass(frozen=True)
class Connection:
    """Outcome of joining three picked vertices with a triangle.

    Attributes
    ----------
    row : np.ndarray or None
        Triangle to add, None when it is refused.
    flip : np.ndarray
        Indices of the faces to reverse so the winding stays consistent.
    reason : str
        Why the triangle is refused, empty when it is not.
    """

    row: np.ndarray | None
    flip: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    reason: str = ""


def face_pieces(faces: np.ndarray) -> np.ndarray:
    """Return a label per face, equal for faces joined through shared edges.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).

    Returns
    -------
    np.ndarray
        Piece label of each face, shape (M,).
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(faces) == 0:
        return np.zeros(0, dtype=np.int64)
    edges = np.sort(_directed_edges(faces), axis=1)
    n = int(edges.max()) + 1
    _, edge_ids = np.unique(edges[:, 0] * n + edges[:, 1], return_inverse=True)
    # Faces and edges form one bipartite graph, so its components are the pieces.
    count = len(faces)
    owner = np.tile(np.arange(count), 3)
    size = count + int(edge_ids.max()) + 1
    graph = coo_matrix(
        (np.ones(len(owner), dtype=np.int8), (owner, count + edge_ids.ravel())),
        shape=(size, size),
    )
    return connected_components(graph, directed=False)[1][:count].astype(np.int64)


def _plan(
    vertices: np.ndarray,
    faces: np.ndarray,
    picks: Sequence[int],
    pieces: Callable[[], tuple[np.ndarray, np.ndarray]] | None,
) -> tuple[np.ndarray | None, np.ndarray, str]:
    none = np.zeros(0, dtype=np.int64)
    tri = np.asarray(picks, dtype=np.int64)
    if len(set(tri.tolist())) != 3:
        return None, none, "Pick three different vertices"
    a, b, c = vertices[tri]
    normal = np.cross(b - a, c - a)
    if np.linalg.norm(normal) == 0:
        return None, none, "The picks lie on one line"

    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(faces) and (np.sort(faces, axis=1) == np.sort(tri)).all(axis=1).any():
        return None, none, "That triangle already exists"

    edges = _directed_edges(faces)
    owner = np.tile(np.arange(len(faces)), 3)
    keep, flip = [], []
    for u, v in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
        same = owner[(edges[:, 0] == u) & (edges[:, 1] == v)]
        opposite = owner[(edges[:, 0] == v) & (edges[:, 1] == u)]
        if len(same) + len(opposite) >= 2:
            return None, none, "That edge already has two faces"
        flip.extend(same.tolist())
        keep.extend(opposite.tolist())

    if keep and flip:
        if pieces is None:
            return None, none, "The windings disagree"
        labels, sizes = pieces()
        keep, flip = np.unique(labels[keep]), np.unique(labels[flip])
        if np.intersect1d(keep, flip).size:
            return None, none, "The windings disagree within one piece"
        if sizes[flip].sum() <= sizes[keep].sum():
            return tri, flip, ""
        return tri[::-1].copy(), keep, ""

    if keep or flip:
        return (tri[::-1].copy() if flip else tri), none, ""

    around = faces[np.isin(faces, tri).any(axis=1)]
    if len(around) == 0:
        return tri, none, ""
    fa, fb, fc = (vertices[around[:, i]] for i in range(3))
    reference = np.cross(fb - fa, fc - fa).sum(axis=0)
    return (tri[::-1].copy() if normal @ reference < 0 else tri), none, ""


def plan_triangle(
    vertices: np.ndarray, faces: np.ndarray, picks: Sequence[int]
) -> Connection:
    """Return how to add a triangle through three picked vertices.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    picks : sequence of int
        Three vertex indices.

    Returns
    -------
    Connection
        Triangle wound like ``connect_triangle`` winds it, except that when
        neighbours from two separate pieces demand opposite windings, the
        triangle follows the larger side and the faces of the smaller side
        are listed for reversal.
    """
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    labels = []

    def pieces():
        if not labels:
            labels.append(face_pieces(faces))
        return labels[0], np.bincount(labels[0])

    row, flip, reason = _plan(vertices, faces, picks, pieces)
    if len(flip):
        flip = np.flatnonzero(np.isin(labels[0], flip))
    return Connection(row, flip, reason)


def connect_triangle(
    vertices: np.ndarray, faces: np.ndarray, picks: Sequence[int]
) -> np.ndarray | None:
    """Return a triangle through three picked vertices, wound to fit the mesh.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    picks : sequence of int
        Three vertex indices.

    Returns
    -------
    np.ndarray or None
        Triangle row agreeing with the winding of every face sharing one of
        its edges, or None if the picks repeat, enclose no area, duplicate a
        face, use an edge that already has two faces, or neighbours demand
        opposite windings.
    """
    return _plan(vertices, faces, picks, None)[0]


def _match_rows(faces: np.ndarray, rows: np.ndarray) -> np.ndarray:
    dtype = [("a", np.int64), ("b", np.int64), ("c", np.int64)]

    def keys(array: np.ndarray) -> np.ndarray:
        array = np.sort(np.asarray(array, dtype=np.int64).reshape(-1, 3), axis=1)
        return np.ascontiguousarray(array).view(dtype).ravel()

    found = np.full(len(rows), -1, dtype=np.int64)
    if len(rows) == 0 or len(faces) == 0:
        return found
    face_keys, row_keys = keys(faces), keys(rows)
    order = np.argsort(row_keys)
    at = np.minimum(np.searchsorted(row_keys[order], face_keys), len(rows) - 1)
    hit = row_keys[order][at] == face_keys
    found[order[at[hit]]] = np.flatnonzero(hit)
    return found


def _rewind(faces: np.ndarray, rows: np.ndarray) -> np.ndarray:
    at = _match_rows(faces, rows)
    faces[at[at >= 0]] = rows[at >= 0]
    return faces


def add_connection(
    faces: np.ndarray, row: np.ndarray, flipped: np.ndarray
) -> np.ndarray:
    """Return ``faces`` with ``flipped`` reversed and ``row`` appended.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).
    row : np.ndarray
        Triangle to add.
    flipped : np.ndarray
        Faces to reverse as wound before the reversal, matched by vertex set.

    Returns
    -------
    np.ndarray
        New triangles, shape (M + 1, 3).
    """
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3).copy()
    flipped = np.asarray(flipped, dtype=np.int64).reshape(-1, 3)
    faces = _rewind(faces, flipped[:, ::-1])
    return np.vstack([faces, np.asarray(row, dtype=np.int64).reshape(1, 3)])


def remove_connection(
    faces: np.ndarray, row: np.ndarray, flipped: np.ndarray
) -> np.ndarray:
    """Return ``faces`` without ``row`` and with ``flipped`` wound back.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).
    row : np.ndarray
        Triangle to remove, matched by vertex set in either winding.
    flipped : np.ndarray
        Faces as wound before ``add_connection`` reversed them.

    Returns
    -------
    np.ndarray
        New triangles.
    """
    faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    at = _match_rows(faces, np.asarray(row).reshape(1, 3))
    faces = np.delete(faces, at[at >= 0], axis=0)
    return _rewind(faces, np.asarray(flipped, dtype=np.int64).reshape(-1, 3))


def next_base_edge(
    vertices: np.ndarray,
    faces: np.ndarray,
    triangle: Sequence[int],
    snapped: int,
) -> tuple[int, int] | None:
    """Return the edge of a strip's last triangle the next one grows from.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles including ``triangle``, at least those around it.
    triangle : sequence of int
        Vertices of the strip's last triangle.
    snapped : int
        Vertex the next triangle would reach, -1 for none.

    Returns
    -------
    tuple of int or None
        The edge of ``triangle`` used by no other face that lies nearest
        ``snapped``, measured to the edge's segment, the first such edge
        when ``snapped`` is -1, and None when every edge is shared.
    """
    faces = np.asarray(faces).reshape(-1, 3)
    tri = [int(v) for v in triangle]
    edges = [(tri[i], tri[(i + 1) % 3]) for i in range(3)]
    edges = [
        (u, v)
        for u, v in edges
        if int(((faces == u).any(axis=1) & (faces == v).any(axis=1)).sum()) == 1
    ]
    if not edges or snapped < 0:
        return edges[0] if edges else None

    point = vertices[snapped]

    def distance(edge: tuple[int, int]) -> float:
        a, b = vertices[list(edge)]
        t = np.clip((point - a) @ (b - a) / ((b - a) @ (b - a)), 0.0, 1.0)
        return float(np.linalg.norm(a + t * (b - a) - point))

    return min(edges, key=distance)


class VertexFaces:
    """Triangles around each vertex, so queries stay local on large meshes.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).
    n : int
        Number of vertices.
    """

    def __init__(self, faces: np.ndarray, n: int):
        flat = np.asarray(faces, dtype=np.int64).ravel()
        order = np.argsort(flat, kind="stable")
        self._faces_of = order // 3
        self._offsets = np.searchsorted(flat[order], np.arange(n + 1))

    def around(self, ids: Sequence[int]) -> np.ndarray:
        """Return the triangles that use any of the given vertices.

        Parameters
        ----------
        ids : sequence of int
            Vertex indices.

        Returns
        -------
        np.ndarray
            Sorted triangle indices.
        """
        ids = np.asarray(ids, dtype=np.int64)
        start, stop = self._offsets[ids], self._offsets[ids + 1]
        return np.unique(
            np.concatenate([self._faces_of[a:b] for a, b in zip(start, stop)])
        )


class ConnectIndex:
    """Per-mesh lookups that keep Connect's queries local on large meshes.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).
    lookup : VertexFaces, optional
        Triangles around each vertex, built from ``faces`` when not given.

    Attributes
    ----------
    faces : np.ndarray
        The triangles the lookups were built from, shape (M, 3).
    edges : np.ndarray
        Boundary edges, shape (K, 2).
    reach : float
        Median edge length, the distance within which snapping prefers a
        boundary vertex.
    """

    def __init__(
        self,
        vertices: np.ndarray,
        faces: np.ndarray,
        lookup: VertexFaces | None = None,
    ):
        self.faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
        self.edges = boundary_edges(self.faces)
        directed = _directed_edges(self.faces)
        lengths = np.linalg.norm(
            vertices[directed[:, 0]] - vertices[directed[:, 1]], axis=1
        )
        self.reach = float(np.median(lengths)) if len(lengths) else 0.0

        self._lookup = lookup or VertexFaces(self.faces, len(vertices))
        self._pieces: tuple[np.ndarray, np.ndarray] | None = None

    def around(self, ids: Sequence[int]) -> np.ndarray:
        """Return the triangles that use any of the given vertices."""
        return self._lookup.around(ids)

    def snap(
        self, vertices: np.ndarray, face: int, point: np.ndarray, boundary: np.ndarray
    ) -> int:
        """Return what ``snap_vertex`` returns on the whole mesh with ``reach``.

        Parameters
        ----------
        vertices : np.ndarray
            Vertex coordinates, shape (N, 3).
        face : int
            Triangle under the cursor, -1 for none.
        point : np.ndarray
            Cursor position on the surface.
        boundary : np.ndarray
            Boolean mask over the vertices marking boundary vertices.

        Returns
        -------
        int
            Snapped vertex, -1 when there is no face.
        """
        if face < 0:
            return -1
        rows = np.concatenate([[face], self.around(self.faces[face])])
        return snap_vertex(vertices, self.faces[rows], 0, point, boundary, self.reach)

    def plan(self, vertices: np.ndarray, picks: Sequence[int]) -> Connection:
        """Return what ``plan_triangle`` returns on the whole mesh.

        Parameters
        ----------
        vertices : np.ndarray
            Vertex coordinates, shape (N, 3).
        picks : sequence of int
            Three vertex indices.

        Returns
        -------
        Connection
            Triangle to add and faces to reverse, or the refusal reason.
        """
        picks = np.asarray(picks, dtype=np.int64)
        rows = self.around(picks)

        def pieces():
            labels, sizes = self._piece_labels()
            return labels[rows], sizes

        row, flip, reason = _plan(vertices, self.faces[rows], picks, pieces)
        if len(flip):
            flip = np.flatnonzero(np.isin(self._piece_labels()[0], flip))
        return Connection(row, flip, reason)

    def _piece_labels(self) -> tuple[np.ndarray, np.ndarray]:
        if self._pieces is None:
            labels = face_pieces(self.faces)
            self._pieces = (labels, np.bincount(labels))
        return self._pieces


class ConnectPreview:
    """Draws boundary edges, picked vertices and the pending triangle.

    Parameters
    ----------
    renderer : vtk.vtkRenderer
        Renderer the preview is added to.
    color : sequence of float
        RGB colour of a triangle that can be added.
    warning : sequence of float
        RGB colour of a triangle that cannot be added.
    """

    def __init__(
        self,
        renderer: vtk.vtkRenderer,
        color: Sequence[float],
        warning: Sequence[float],
    ):
        self._renderer = renderer
        self._color = tuple(color)
        self._warning = tuple(warning)
        self._actors = []

    def show(
        self,
        vertices: np.ndarray,
        edges: np.ndarray,
        picks: Sequence[int],
        ghost: np.ndarray | None,
        valid: bool,
        hover: int = -1,
    ) -> None:
        """Show the current state of the tool.

        Parameters
        ----------
        vertices : np.ndarray
            Vertex coordinates, shape (N, 3).
        edges : np.ndarray
            Boundary edges drawn as lines, shape (K, 2).
        picks : sequence of int
            Picked vertices drawn as points.
        ghost : np.ndarray or None
            Triangle row drawn translucently, None for none.
        valid : bool
            Whether the ghost can be added.
        hover : int, optional
            Vertex under the cursor, drawn smaller than the picks; -1 for none.
        """
        self.hide()
        points = vtk.vtkPoints()
        points.SetData(
            numpy_support.numpy_to_vtk(
                np.ascontiguousarray(vertices, dtype=np.float64), deep=True
            )
        )
        picks = np.asarray(picks, dtype=np.int64).reshape(-1)
        if len(edges):
            self._add(points, "SetLines", 2, edges, self._color, 1.0, line_width=3)
        if len(picks):
            self._add(points, "SetVerts", 1, picks, self._color, 1.0, point_size=12)
        if hover >= 0:
            lighter = tuple(0.5 + 0.5 * c for c in self._color)
            self._add(points, "SetVerts", 1, [hover], lighter, 1.0, point_size=8)
        if ghost is not None:
            color = self._color if valid else self._warning
            self._add(points, "SetPolys", 3, np.asarray(ghost), color, 0.6)
        return None

    def _add(
        self,
        points: vtk.vtkPoints,
        setter: str,
        size: int,
        ids: np.ndarray,
        color: Sequence[float],
        opacity: float,
        line_width: float = 0,
        point_size: float = 0,
    ) -> None:
        cells = vtk.vtkCellArray()
        cells.SetData(
            size,
            numpy_support.numpy_to_vtkIdTypeArray(
                np.ascontiguousarray(ids, dtype=np.int64).ravel(), deep=True
            ),
        )
        polydata = vtk.vtkPolyData()
        polydata.SetPoints(points)
        getattr(polydata, setter)(cells)

        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputData(polydata)
        mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(-2, -2)
        mapper.SetRelativeCoincidentTopologyLineOffsetParameters(-2, -2)
        mapper.SetRelativeCoincidentTopologyPointOffsetParameter(-2)
        actor = vtk.vtkActor()
        actor.SetMapper(mapper)
        actor.SetPickable(False)
        prop = actor.GetProperty()
        prop.SetColor(*color)
        prop.SetOpacity(opacity)
        prop.SetAmbient(0.5)
        if line_width:
            prop.SetLineWidth(line_width)
        if point_size:
            prop.SetPointSize(point_size)
            prop.SetRenderPointsAsSpheres(True)
        self._renderer.AddActor(actor)
        self._actors.append(actor)
        return None

    def hide(self) -> None:
        """Remove the preview, if one is shown."""
        for actor in self._actors:
            self._renderer.RemoveActor(actor)
        self._actors = []
        return None
