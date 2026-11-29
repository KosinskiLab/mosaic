"""
Highlight a mesh defect on top of the mesh without touching its actor.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import numpy as np
from qtpy.QtGui import QColor
from vtkmodules.util import numpy_support
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkRenderer

from ..meshing.defects.check import MeshDefect
from ..stylesheets import Colors

__all__ = ["DefectHighlight"]


class DefectHighlight:
    """Semi-transparent patch over the faces around one mesh defect.

    Parameters
    ----------
    renderer : vtkRenderer
        Renderer the patch is added to.
    """

    def __init__(self, renderer: vtkRenderer):
        self.renderer = renderer
        self.defect: MeshDefect | None = None
        self._actor: vtkActor | None = None
        self._solid: vtkActor | None = None

    def show(
        self,
        vertices: np.ndarray,
        faces: np.ndarray,
        defect: MeshDefect,
        color: str = Colors.WARNING,
        aim: bool = True,
        base_color: "tuple[float, float, float] | None" = None,
    ) -> None:
        """Highlight ``defect`` and optionally turn the camera towards it.

        Parameters
        ----------
        vertices : np.ndarray
            Mesh vertex coordinates, shape (N, 3).
        faces : np.ndarray
            Mesh triangles, shape (M, 3).
        defect : MeshDefect
            Defect of this mesh to show.
        color : str, optional
            Color of the highlight patch.
        aim : bool, optional
            Whether to turn the camera towards the defect.
        base_color : tuple of float, optional
            Mesh colour; when given, the patch is also drawn opaque in it under
            the highlight, so it stays solid when the mesh around is faded.
        """
        self.hide()
        vertices = np.asarray(vertices, dtype=np.float64)
        faces = np.asarray(faces, dtype=np.int64)

        selected = np.isin(faces, defect.vertices).any(axis=1)
        selected = np.isin(faces, np.unique(faces[selected])).any(axis=1)
        patch = faces[selected]

        points = vtkPoints()
        points.SetData(numpy_support.numpy_to_vtk(vertices, deep=True))
        cells = vtkCellArray()
        cells.SetData(
            3, numpy_support.numpy_to_vtkIdTypeArray(patch.ravel(), deep=True)
        )
        polydata = vtkPolyData()
        polydata.SetPoints(points)
        polydata.SetPolys(cells)

        mapper = vtkPolyDataMapper()
        mapper.SetInputData(polydata)
        mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(-2, -2)
        actor = vtkActor()
        actor.SetMapper(mapper)
        prop = actor.GetProperty()
        prop.SetColor(QColor(color).getRgbF()[:3])
        prop.SetOpacity(0.55)
        prop.SetAmbient(0.5)
        self.renderer.AddActor(actor)
        self._actor, self.defect = actor, defect

        if base_color is not None:
            solid_mapper = vtkPolyDataMapper()
            solid_mapper.SetInputData(polydata)
            solid_mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(-1, -1)
            self._solid = vtkActor()
            self._solid.SetMapper(solid_mapper)
            self._solid.GetProperty().SetColor(*base_color[:3])
            self.renderer.AddActor(self._solid)

        if not aim:
            return None

        target = vertices[defect.vertices].mean(axis=0)
        tri = vertices[patch]
        direction = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]).sum(axis=0)
        camera = self.renderer.GetActiveCamera()
        if np.linalg.norm(direction) < np.finfo(float).eps:
            direction = np.subtract(camera.GetPosition(), camera.GetFocalPoint())
        direction = direction / np.linalg.norm(direction)
        distance = 3 * np.ptp(vertices[np.unique(patch)], axis=0).max()
        camera.SetFocalPoint(*target)
        camera.SetPosition(*(target + direction * distance))
        self.renderer.ResetCameraClippingRange()
        return None

    def set_opacity(self, value: float) -> None:
        """Set the opacity of the patch if one is shown.

        Parameters
        ----------
        value : float
            Patch opacity from 0 (transparent) to 1 (opaque).
        """
        if self._actor is not None:
            self._actor.GetProperty().SetOpacity(value)
        return None

    def hide(self) -> None:
        """Remove the patch, if one is shown."""
        for actor in (self._actor, self._solid):
            if actor is not None:
                self.renderer.RemoveActor(actor)
        self._actor, self._solid, self.defect = None, None, None
        return None
