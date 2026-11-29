"""
Triangle selection for the Erase tool.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Sequence

import numpy as np
import vtk
from vtkmodules.util import numpy_support

__all__ = ["ErasePreview", "faces_under_brush"]


def faces_under_brush(
    centres: np.ndarray, hit_point: np.ndarray, radius: float, face: int = -1
) -> np.ndarray:
    """Return the triangles a brush stamp selects.

    Parameters
    ----------
    centres : np.ndarray
        Centre of each triangle, shape (M, 3).
    hit_point : np.ndarray
        Brush centre on the surface.
    radius : float
        Brush radius.
    face : int, optional
        Triangle under the cursor, always selected; -1 for none.

    Returns
    -------
    np.ndarray
        Boolean mask over the triangles: the one under the cursor and every
        one whose centre lies inside the brush.
    """
    selected = np.linalg.norm(centres - hit_point, axis=1) <= radius
    if 0 <= face < len(centres):
        selected[face] = True
    return selected


class ErasePreview:
    """Draws the triangles selected for erasing on top of the mesh.

    Parameters
    ----------
    renderer : vtk.vtkRenderer
        Renderer the preview is added to.
    color : sequence of float
        RGB colour of the selected triangles.
    opacity : float, optional
        Opacity of the selected triangles.
    """

    def __init__(
        self,
        renderer: vtk.vtkRenderer,
        color: Sequence[float],
        opacity: float = 0.6,
    ):
        self._renderer = renderer
        self._color = tuple(color)
        self._opacity = opacity
        self._actor = None

    def show(self, vertices: np.ndarray, faces: np.ndarray) -> None:
        """Show ``faces`` as the current selection.

        Parameters
        ----------
        vertices : np.ndarray
            Vertex coordinates, shape (N, 3).
        faces : np.ndarray
            Selected triangles, shape (K, 3).
        """
        self.hide()
        points = vtk.vtkPoints()
        points.SetData(
            numpy_support.numpy_to_vtk(
                np.ascontiguousarray(vertices, dtype=np.float64), deep=True
            )
        )
        cells = vtk.vtkCellArray()
        cells.SetData(
            3,
            numpy_support.numpy_to_vtkIdTypeArray(
                np.ascontiguousarray(faces, dtype=np.int64).ravel(), deep=True
            ),
        )
        polydata = vtk.vtkPolyData()
        polydata.SetPoints(points)
        polydata.SetPolys(cells)

        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputData(polydata)
        mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(-2, -2)
        self._actor = vtk.vtkActor()
        self._actor.SetMapper(mapper)
        self._actor.SetPickable(False)
        prop = self._actor.GetProperty()
        prop.SetColor(*self._color)
        prop.SetOpacity(self._opacity)
        prop.SetAmbient(0.5)
        self._renderer.AddActor(self._actor)
        return None

    def hide(self) -> None:
        """Remove the preview, if one is shown."""
        if self._actor is not None:
            self._renderer.RemoveActor(self._actor)
            self._actor = None
        return None
