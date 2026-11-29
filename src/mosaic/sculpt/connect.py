"""
Vertex picking and triangle creation for the Connect tool.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Sequence

import numpy as np
import vtk
from vtkmodules.util import numpy_support

__all__ = [
    "ConnectIndex",
    "ConnectPreview",
    "boundary_edges",
    "connect_triangle",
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
    tri = np.asarray(picks, dtype=np.int64)
    if len(set(tri.tolist())) != 3:
        return None
    a, b, c = vertices[tri]
    normal = np.cross(b - a, c - a)
    if np.linalg.norm(normal) == 0:
        return None

    faces = np.asarray(faces)
    if len(faces) and (np.sort(faces, axis=1) == np.sort(tri)).all(axis=1).any():
        return None

    edges = _directed_edges(faces)
    keep = flip = 0
    for u, v in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
        same = int(((edges[:, 0] == u) & (edges[:, 1] == v)).sum())
        opposite = int(((edges[:, 0] == v) & (edges[:, 1] == u)).sum())
        if same + opposite >= 2:
            return None
        flip += same
        keep += opposite
    if keep and flip:
        return None

    if keep or flip:
        return tri[::-1].copy() if flip else tri

    around = faces[np.isin(faces, tri).any(axis=1)]
    if len(around) == 0:
        return tri
    fa, fb, fc = (vertices[around[:, i]] for i in range(3))
    reference = np.cross(fb - fa, fc - fa).sum(axis=0)
    return tri[::-1].copy() if normal @ reference < 0 else tri


class ConnectIndex:
    """Per-mesh lookups that keep Connect's queries local on large meshes.

    Parameters
    ----------
    vertices : np.ndarray
        Vertex coordinates, shape (N, 3).
    faces : np.ndarray
        Triangles, shape (M, 3).

    Attributes
    ----------
    edges : np.ndarray
        Boundary edges, shape (K, 2).
    reach : float
        Median edge length, the distance within which snapping prefers a
        boundary vertex.
    """

    def __init__(self, vertices: np.ndarray, faces: np.ndarray):
        self.faces = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
        self.edges = boundary_edges(self.faces)
        directed = _directed_edges(self.faces)
        lengths = np.linalg.norm(
            vertices[directed[:, 0]] - vertices[directed[:, 1]], axis=1
        )
        self.reach = float(np.median(lengths)) if len(lengths) else 0.0

        flat = self.faces.ravel()
        order = np.argsort(flat, kind="stable")
        self._faces_of = order // 3
        self._offsets = np.searchsorted(flat[order], np.arange(len(vertices) + 1))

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
        start, stop = self._offsets[ids], self._offsets[np.asarray(ids) + 1]
        return np.unique(
            np.concatenate([self._faces_of[a:b] for a, b in zip(start, stop)])
        )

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

    def triangle(self, vertices: np.ndarray, picks: Sequence[int]) -> np.ndarray | None:
        """Return what ``connect_triangle`` returns on the whole mesh.

        Parameters
        ----------
        vertices : np.ndarray
            Vertex coordinates, shape (N, 3).
        picks : sequence of int
            Three vertex indices.

        Returns
        -------
        np.ndarray or None
            Triangle row, or None when the triangle is refused.
        """
        picks = np.asarray(picks, dtype=np.int64)
        return connect_triangle(vertices, self.faces[self.around(picks)], picks)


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
