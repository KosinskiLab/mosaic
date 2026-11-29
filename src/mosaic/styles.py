"""
Style classes facilitating unique interactions with the vtk viewer.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np
import vtk

from mosaic.viewport import hardware_picking

if TYPE_CHECKING:
    from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor

    from .interactor import DataContainerInteractor


class CurveBuilderInteractorStyle(vtk.vtkInteractorStyleRubberBandPick):
    """VTK interactor style for building spline curves."""

    def __init__(
        self,
        vtk_widget: "QVTKRenderWindowInteractor",
        data_pane: "DataContainerInteractor",
    ):
        super().__init__()
        self.vtk_widget = vtk_widget
        self.data_pane = data_pane
        self.renderer = vtk_widget.GetRenderWindow().GetRenderers().GetFirstRenderer()

        self.points = []
        self.actors = []
        self.selected_actor = None
        self.current_connection = None
        self._base_size = 8

        self.prop_picker = vtk.vtkPropPicker()
        self.world_picker = vtk.vtkWorldPointPicker()

        self.AddObserver("LeftButtonPressEvent", self.on_left_button_down)
        self.AddObserver("MouseMoveEvent", self.on_mouse_move)
        self.AddObserver("LeftButtonReleaseEvent", self.on_left_button_release)
        self.AddObserver("KeyPressEvent", self.on_key_press)

    def _event_to_worldposition(self, position: Sequence[int]):
        event_position = (position[0], position[1], 0)
        r = self.renderer
        self.world_picker.Pick(*event_position, r)
        world_position = self.world_picker.GetPickPosition()

        camera = r.GetActiveCamera()
        camera_plane = vtk.vtkPlane()
        camera_plane.SetNormal(camera.GetDirectionOfProjection())
        camera_plane.SetOrigin(world_position)

        t = vtk.mutable(0.0)
        x = [0, 0, 0]
        camera_plane.IntersectWithLine(camera.GetPosition(), world_position, t, x)
        return x

    def on_left_button_down(self, obj: vtk.vtkInteractorStyle, event: str):
        """Handle left button press events"""
        event_position = [*self.GetInteractor().GetEventPosition(), 0]

        with hardware_picking(self.renderer):
            self.prop_picker.Pick(*event_position, self.renderer)
        picked_actor = self.prop_picker.GetActor()

        world_position = self._event_to_worldposition(event_position)

        func = self._handle_spline_interaction
        if picked_actor in self.actors:
            self.selected_actor = picked_actor
            func = self._update_point_position

        func(position=world_position, actor=picked_actor)
        return self.OnLeftButtonDown()

    def on_left_button_release(self, obj: vtk.vtkInteractorStyle, event: str):
        self.selected_actor = None
        return self.OnLeftButtonUp()

    def on_mouse_move(self, obj: vtk.vtkInteractorStyle, event: str):
        """Handle mouse move events"""
        if self.selected_actor is None:
            return self.OnMouseMove()

        click_pos = [*self.GetInteractor().GetEventPosition(), 0]
        world_position = self._event_to_worldposition(click_pos)
        return self._update_point_position(position=world_position)

    def cleanup(self):
        """Remove all temporary visualization actors"""
        for actor in self.actors:
            self.renderer.RemoveActor(actor)
        if self.current_connection:
            self.renderer.RemoveActor(self.current_connection)

        self.points.clear()
        self.actors.clear()
        self.selected_actor = None
        self.current_connection = None
        self.vtk_widget.GetRenderWindow().Render()

    def _create_point_actor(self, position: Sequence[int]):
        """Create a VTK actor for a control point"""
        point_data = vtk.vtkPoints()
        point_data.InsertNextPoint(position)

        vertices = vtk.vtkCellArray()
        vertices.InsertNextCell(1)
        vertices.InsertCellPoint(0)

        poly_data = vtk.vtkPolyData()
        poly_data.SetPoints(point_data)
        poly_data.SetVerts(vertices)

        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputData(poly_data)
        mapper.SetResolveCoincidentTopologyToPolygonOffset()

        actor = vtk.vtkActor()
        actor.SetMapper(mapper)
        actor.GetProperty().SetColor(0, 1, 1)
        actor.GetProperty().SetPointSize(self._base_size)
        actor.GetProperty().SetRenderPointsAsSpheres(True)

        return actor

    def _handle_spline_interaction(self, position: Sequence[int], actor: vtk.vtkActor):
        """Handle spline interaction events"""
        try:
            index = self.data_pane.container.get_actors().index(actor)
        except Exception:
            index = None

        if index is not None:
            point_locator = vtk.vtkPointLocator()
            point_locator.SetDataSet(actor.GetMapper().GetInput())
            point_locator.BuildLocator()

            closest_point_id = point_locator.FindClosestPoint(position)
            closest_point = (
                actor.GetMapper().GetInput().GetPoints().GetPoint(closest_point_id)
            )
            position = closest_point

        self.points.append(position)

        actor = self._create_point_actor(position)
        self.actors.append(actor)
        self.renderer.AddActor(actor)
        self._update_visualization()

    def _update_point_position(self, position: Sequence[int], **kwargs):
        """Update the position of a control point"""
        try:
            index = self.actors.index(self.selected_actor)
        except ValueError:
            return None

        self.points[index] = np.array(position)
        point_data = self.selected_actor.GetMapper().GetInput().GetPoints()
        point_data.SetPoint(0, position)
        point_data.Modified()
        self._update_visualization()

    def _update_visualization(self):
        """Update the spline visualization"""
        if len(self.points) < 2:
            return None

        if self.current_connection:
            self.renderer.RemoveActor(self.current_connection)

        vtkPoints = vtk.vtkPoints()
        for point in self.points:
            vtkPoints.InsertNextPoint(point)

        spline = vtk.vtkParametricSpline()
        spline.SetPoints(vtkPoints)
        spline.SetParameterizeByLength(1)
        spline.SetClosed(0)

        curve_source = vtk.vtkParametricFunctionSource()
        curve_source.SetParametricFunction(spline)
        curve_source.SetUResolution(200)
        curve_source.Update()

        tube_filter = vtk.vtkTubeFilter()
        tube_filter.SetInputConnection(curve_source.GetOutputPort())
        tube_filter.SetRadius(self._base_size * 0.05)
        tube_filter.SetNumberOfSides(8)
        tube_filter.SetVaryRadiusToVaryRadiusOff()
        tube_filter.Update()

        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputConnection(tube_filter.GetOutputPort())
        mapper.SetResolveCoincidentTopologyToPolygonOffset()
        mapper.SetScalarVisibility(False)

        self.current_connection = vtk.vtkActor()
        self.current_connection.SetMapper(mapper)
        self.current_connection.GetProperty().SetColor(1, 1, 0)
        self.renderer.AddActor(self.current_connection)
        self.vtk_widget.GetRenderWindow().Render()

    def _add_points_to_cluster(self):
        """Create the final spline parametrization"""
        self.data_pane.container.add(points=self.points)
        self.data_pane.data_changed.emit()
        return self.data_pane.render()

    def on_key_press(self, obj: vtk.vtkInteractorStyle, event: str):
        key = self.GetInteractor().GetKeySym().lower()
        if key in ["return", "enter", "delete"]:
            self._add_points_to_cluster()
            self.cleanup()

        return self.OnKeyPress()
