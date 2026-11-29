from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import vtk

from mosaic.sculpt.controller import EventKind
from mosaic.sculpt.mode import SculptInteractorStyle


def _style():
    renderer = vtk.vtkRenderer()
    window = vtk.vtkRenderWindow()
    window.SetSize(200, 200)
    window.AddRenderer(renderer)
    widget = SimpleNamespace(GetRenderWindow=lambda: window)
    controller = Mock(session=SimpleNamespace(tool="smooth", in_stroke=False))
    style = SculptInteractorStyle(widget, Mock(), controller)
    interactor = vtk.vtkGenericRenderWindowInteractor()
    interactor.SetRenderWindow(window)
    interactor.EnableRenderOff()
    interactor.SetInteractorStyle(style)
    style.SetDefaultRenderer(renderer)
    return interactor, renderer, controller


def test_right_drag_orbits_inside_a_tool():
    interactor, renderer, controller = _style()
    before = np.array(renderer.GetActiveCamera().GetPosition())
    interactor.SetEventInformation(100, 100, 0, 0)
    interactor.InvokeEvent("RightButtonPressEvent")
    interactor.SetEventInformation(140, 120, 0, 0)
    interactor.InvokeEvent("MouseMoveEvent")
    interactor.InvokeEvent("RightButtonReleaseEvent")
    after = np.array(renderer.GetActiveCamera().GetPosition())
    assert not np.allclose(before, after)
    assert call.handle_event(EventKind.LMB_DOWN, 100, 100) not in controller.mock_calls


def test_wheel_zooms_inside_a_tool():
    interactor, renderer, _ = _style()
    before = np.array(renderer.GetActiveCamera().GetPosition())
    interactor.SetEventInformation(100, 100, 0, 0)
    interactor.InvokeEvent("MouseWheelForwardEvent")
    after = np.array(renderer.GetActiveCamera().GetPosition())
    assert not np.allclose(before, after)


def test_orbiting_in_sculpt_keeps_the_selection():
    from mosaic.gui import App

    app = SimpleNamespace(cdata=Mock())
    app.cdata.viewport._interaction_mode = "sculpt"
    App.on_right_click(app, None, "RightButtonPressEvent")
    app.cdata.models.deselect.assert_not_called()
