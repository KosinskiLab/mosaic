import numpy as np
import open3d as o3d
import vtk

from mosaic.meshing.defects.check import check_mesh
from mosaic.widgets.defect_highlight import DefectHighlight


def _holed_sphere():
    sphere = o3d.geometry.TriangleMesh.create_sphere(radius=10, resolution=10)
    vs, fs = np.asarray(sphere.vertices), np.asarray(sphere.triangles)[1:]
    return vs, fs, check_mesh(vs, fs)[0]


def test_show_adds_one_actor_and_hide_removes_it():
    renderer = vtk.vtkRenderer()
    vs, fs, defect = _holed_sphere()
    highlight = DefectHighlight(renderer)
    highlight.show(vs, fs, defect)
    assert renderer.GetActors().GetNumberOfItems() == 1
    assert highlight.defect is defect
    highlight.hide()
    assert renderer.GetActors().GetNumberOfItems() == 0
    assert highlight.defect is None


def test_showing_another_defect_replaces_the_patch():
    renderer = vtk.vtkRenderer()
    vs, fs, defect = _holed_sphere()
    highlight = DefectHighlight(renderer)
    highlight.show(vs, fs, defect)
    highlight.show(vs, fs, defect)
    assert renderer.GetActors().GetNumberOfItems() == 1


def test_camera_looks_at_the_defect_from_outside():
    renderer = vtk.vtkRenderer()
    vs, fs, defect = _holed_sphere()
    DefectHighlight(renderer).show(vs, fs, defect)
    camera = renderer.GetActiveCamera()
    target = vs[defect.vertices].mean(0)
    np.testing.assert_allclose(camera.GetFocalPoint(), target, atol=1e-6)
    outward = target - vs.mean(0)
    assert np.dot(np.subtract(camera.GetPosition(), target), outward) > 0


def test_show_without_aim_keeps_the_camera():
    renderer = vtk.vtkRenderer()
    camera = renderer.GetActiveCamera()
    position = (30, 20, 10)
    focal_point = (1, 2, 3)
    camera.SetPosition(*position)
    camera.SetFocalPoint(*focal_point)
    vs, fs, defect = _holed_sphere()
    highlight = DefectHighlight(renderer)
    highlight.show(vs, fs, defect, aim=False)
    assert renderer.GetActors().GetNumberOfItems() == 1
    assert camera.GetPosition() == position
    assert camera.GetFocalPoint() == focal_point


def test_opacity_changes_the_patch():
    renderer = vtk.vtkRenderer()
    vs, fs, defect = _holed_sphere()
    highlight = DefectHighlight(renderer)
    highlight.show(vs, fs, defect)
    highlight.set_opacity(0.2)
    actor = renderer.GetActors().GetItemAsObject(0)
    assert actor.GetProperty().GetOpacity() == 0.2


def test_camera_backs_off_from_a_hole_in_the_middle_of_a_sheet():
    n = 11
    xs, ys = np.meshgrid(np.arange(n, dtype=float), np.arange(n, dtype=float))
    vs = np.stack([xs.ravel(), ys.ravel(), np.zeros(n * n)], axis=1)
    fs = []
    for i in range(n - 1):
        for j in range(n - 1):
            if 4 <= i <= 5 and 4 <= j <= 5:
                continue
            a, b, c, d = i * n + j, i * n + j + 1, (i + 1) * n + j, (i + 1) * n + j + 1
            fs += [[a, b, d], [a, d, c]]
    fs = np.array(fs)
    defect = check_mesh(vs, fs)[0]
    renderer = vtk.vtkRenderer()
    DefectHighlight(renderer).show(vs, fs, defect)
    camera = renderer.GetActiveCamera()
    offset = np.subtract(camera.GetPosition(), camera.GetFocalPoint())
    assert np.linalg.norm(offset) > 1


def test_base_colour_draws_the_area_opaque_under_the_glow():
    renderer = vtk.vtkRenderer()
    vs, fs, defect = _holed_sphere()
    DefectHighlight(renderer).show(vs, fs, defect, base_color=(0.5, 0.5, 0.5))
    opacities = sorted(
        renderer.GetActors().GetItemAsObject(i).GetProperty().GetOpacity()
        for i in range(renderer.GetActors().GetNumberOfItems())
    )
    assert opacities[-1] == 1.0 and opacities[0] < 1.0


def test_camera_frames_the_defect_not_the_whole_mesh():
    import trimesh

    sphere = trimesh.creation.icosphere(subdivisions=5, radius=1000)
    vs, fs = np.asarray(sphere.vertices, float), np.asarray(sphere.faces)[1:]
    defect = check_mesh(vs, fs)[0]
    renderer = vtk.vtkRenderer()
    DefectHighlight(renderer).show(vs, fs, defect)
    camera = renderer.GetActiveCamera()
    distance = np.linalg.norm(np.subtract(camera.GetPosition(), camera.GetFocalPoint()))
    assert distance < 500
