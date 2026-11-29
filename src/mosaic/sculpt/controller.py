"""
The viewport feeds raw screen events through ``handle_event``. The controller
owns the brush settings, the active ``SculptSession``, the polydata writer that
syncs every stamp back to VTK in place, and the overlay actors.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import partial
from typing import TYPE_CHECKING

import numpy as np
import vtk
from qtpy.QtGui import QColor

from mosaic.meshing.utils import _edge_lengths, remove_faces

from ..stylesheets import Colors
from .adapter import (
    PolyDataPointWriter,
    push_face_edit_undo,
    push_topology_undo,
    read_geometry_arrays,
    swap_geometry_topology,
    sync_model_vertices,
)
from .connect import (
    ConnectPreview,
    add_connection,
    next_base_edge,
    remove_connection,
)
from .erase import ErasePreview, faces_under_brush
from .overlay import SculptOverlay
from .session import (
    TOOL_BY_HOTKEY,
    TOOL_BY_ID,
    SculptSession,
    SculptTarget,
)
from .tools import (
    ActiveSet,
    brush_query,
    grab_apply,
    patch_touched_loops,
    smooth_stamp,
)

if TYPE_CHECKING:
    from ..geometry import Geometry
    from .session import PositionRecord

__all__ = ["Brush", "EventKind", "MeshHit", "SculptController"]


class EventKind(Enum):
    LMB_DOWN = auto()
    LMB_UP = auto()
    MOUSE_MOVE = auto()


@dataclass
class Brush:
    radius: float = 10.0


@dataclass
class MeshHit:
    world_position: np.ndarray
    normal: np.ndarray
    face: int = -1


def pick_mesh(
    picker: vtk.vtkCellPicker,
    renderer: vtk.vtkRenderer,
    screen_x: int,
    screen_y: int,
    actor: vtk.vtkActor | None,
) -> MeshHit | None:
    """Cell-pick at the given screen coords. Returns None on miss or wrong actor."""
    if picker.Pick(screen_x, screen_y, 0, renderer) == 0:
        return None
    if picker.GetActor() is not actor:
        return None
    return MeshHit(
        world_position=np.asarray(picker.GetPickPosition(), dtype=np.float64),
        normal=np.asarray(picker.GetPickNormal(), dtype=np.float64),
        face=int(picker.GetCellId()),
    )


# Default per-stamp Laplacian step for Smooth. Small enough that several stamps
# build up gradually but large enough that a single tap is visible.
_DEFAULT_SMOOTH_STRENGTH = 0.25


def _radius_defaults(
    vs: np.ndarray, fs: np.ndarray
) -> tuple[float, tuple[float, float]]:
    """Pick a default brush radius + slider bounds from mesh scale."""
    mean_edge = float(_edge_lengths(vs, fs).mean()) if len(fs) else 0.0
    diag = float(np.linalg.norm(vs.max(axis=0) - vs.min(axis=0))) if len(vs) else 0.0

    if mean_edge > 1e-6:
        default = mean_edge * 8.0
        high = mean_edge * 40.0
    elif diag > 1e-6:
        default = diag * 0.05
        high = diag * 0.5
    else:
        default = 10.0
        high = 1000.0

    if diag > 1e-6:
        high = min(high, diag * 0.5)

    high = max(high, default * 2.0)
    low = max(mean_edge * 0.5, 1e-3)
    return default, (low, high)


class SculptController:
    def __init__(self, brush: Brush | None = None) -> None:
        self.brush = brush or Brush()

        # Track whether the user explicitly chose a radius. If they didn't,
        # ``attach_geometry`` picks a sensible default from the mesh's average
        # edge length so the brush is meaningfully sized on any mesh scale.
        self._radius_set_by_user = brush is not None
        self.session: SculptSession | None = None
        self._geometry = None
        self._writer: PolyDataPointWriter | None = None
        self._renderer = None
        self._mesh_actor = None
        self._picker: vtk.vtkCellPicker | None = None
        self._overlay: SculptOverlay | None = None
        self._render_callback = None
        self._topology_callback = None
        self._status_callback = None
        self._connect_hinted = False

        # Resolves a geometry uuid to the object currently holding it, mirroring
        # ``container.get(uuid)``. Undo/redo closures resolve their target this
        # way at apply-time instead of capturing the geometry object: the
        # interactor's own undo restores *copies* under the same uuid, so a stale
        # object reference would edit an orphan while the visible mesh keeps the
        # sculpted edit. None means "no container wired" (headless/tests), in
        # which case we fall back to the actively-bound geometry.
        self._resolve_geometry = None
        self._last_cursor_world: np.ndarray | None = None
        self._tint_color: tuple[float, float, float] = TOOL_BY_ID["view"].color

        # Avoid round-tripping ``set_color()`` every move when already cleared.
        self._tint_active: bool = False
        self._erase: np.ndarray | None = None
        self._erase_preview: ErasePreview | None = None
        self._erase_hover: ErasePreview | None = None
        self._erase_centres: np.ndarray | None = None
        self._connect_picks: list[int] = []
        self._connect_triangle: tuple[int, int, int] | None = None
        self._connect_preview: ConnectPreview | None = None
        self._connect_shown: tuple | None = None
        self.radius_bounds: tuple[float, float] = (0.5, 500.0)
        self.smooth_strength: float = _DEFAULT_SMOOTH_STRENGTH

    def attach_geometry(self, geometry: "Geometry") -> None:
        vs, fs = read_geometry_arrays(geometry)
        target = SculptTarget(vs=vs, fs=fs)
        default_radius, self.radius_bounds = _radius_defaults(vs, fs)
        if not self._radius_set_by_user:
            self.brush.radius = default_radius

        if self._geometry is not None and self._geometry is not geometry:
            self._clear_tint()

        self._geometry = geometry
        self.session = SculptSession(target)
        self.session.set_tool(self._initial_tool())
        self._writer = PolyDataPointWriter(geometry._data)
        self._tint_active = False
        self._clear_erase()
        self._clear_connect()
        self._apply_tool_color(self.session.tool)

    def detach(self) -> None:
        # Push the rolled-back vertices back to the polydata so the mesh
        # visibly snaps to its pre-stroke state before we tear everything down.
        if (
            self.session is not None
            and self.session.in_stroke
            and self._writer is not None
        ):
            self.session.cancel_stroke()
            self._writer.write(self.session.target.vs)
        self.release_geometry()
        self.unbind_renderer()

    def release_geometry(self) -> None:
        """Drop the bound geometry but keep renderer/overlay alive for rebinding."""
        if self.session is not None:
            self.session.cancel_stroke()
        self._clear_tint()
        self._clear_erase()
        self._clear_connect()
        self.session = None
        self._geometry = None
        self._writer = None
        self._mesh_actor = None

    def bind_renderer(
        self,
        renderer: vtk.vtkRenderer,
        mesh_actor: vtk.vtkActor | None = None,
        render_callback: Callable[[], object] | None = None,
        topology_callback: Callable[[], object] | None = None,
        status_callback: Callable[[str], object] | None = None,
    ) -> None:
        if self._overlay is not None and self._renderer is not None:
            self._overlay.detach(self._renderer)

        self._renderer = renderer
        self._mesh_actor = mesh_actor
        self._render_callback = render_callback
        self._topology_callback = topology_callback
        self._status_callback = status_callback
        self._connect_hinted = False
        self._picker = vtk.vtkCellPicker()
        self._picker.SetTolerance(0.001)
        self._overlay = SculptOverlay()
        self._overlay.attach(renderer)
        self._erase_preview = ErasePreview(renderer, TOOL_BY_ID["erase"].color)
        self._erase_hover = ErasePreview(
            renderer, TOOL_BY_ID["erase"].color, opacity=0.25
        )
        self._connect_preview = ConnectPreview(
            renderer,
            QColor(Colors.SUCCESS).getRgbF()[:3],
            QColor(Colors.WARNING).getRgbF()[:3],
        )
        if self.session is not None:
            self._apply_tool_color(self.session.tool)

    def set_geometry_resolver(
        self, resolver: "Callable[[str], Geometry | None]"
    ) -> None:
        """Wire how undo/redo finds the live geometry for a uuid."""
        self._resolve_geometry = resolver

    def _resolve_live(self, uuid: str):
        """Return the geometry currently under ``uuid``, or None if it is gone."""
        if uuid is None:
            return None
        if self._resolve_geometry is None:
            return self._geometry
        return self._resolve_geometry(uuid)

    def bind_mesh_actor(self, mesh_actor: vtk.vtkActor) -> None:
        """Record which actor the cell-picker should match against."""
        self._mesh_actor = mesh_actor

    def unbind_renderer(self) -> None:
        if self._overlay is not None and self._renderer is not None:
            self._overlay.detach(self._renderer)

        self._clear_erase()
        self._clear_connect()
        self._overlay = None
        self._erase_preview = None
        self._erase_hover = None
        self._connect_preview = None
        self._renderer = None
        self._mesh_actor = None
        self._picker = None
        self._render_callback = None
        self._topology_callback = None

    def _apply_tint(self, indices: np.ndarray) -> None:
        """Color ``indices`` with the active tool's tint, on the source mesh."""
        if self._geometry is None or indices.size == 0:
            self._clear_tint()
            return None

        self._geometry.color_points(
            indices.astype(np.int32, copy=False), self._tint_color
        )
        self._tint_active = True
        return None

    def _clear_tint(self) -> None:
        """Restore the mesh to its base color (a no-op if it already is)."""
        if not self._tint_active or self._geometry is None:
            return None

        self._geometry.set_color()
        self._tint_active = False
        return None

    def set_tool(self, tool: str) -> None:
        self._clear_erase()
        self._clear_connect()
        self._apply_tool_color(tool)
        if self.session is None:
            return None

        self.session.set_tool(tool)
        self._redraw_connect()
        return None

    def set_radius(self, value: float) -> None:
        self.brush.radius = max(float(value), 1e-3)
        self._radius_set_by_user = True
        self.refresh_cursor_radius()

    def set_smooth_strength(self, value: float) -> None:
        """Update the Smooth-tool per-stamp Laplacian alpha. Clamped to [0, 1]."""
        self.smooth_strength = max(0.0, min(1.0, float(value)))

    def handle_hotkey(self, key: str) -> None:
        if self.session is None:
            return None
        tool = TOOL_BY_HOTKEY.get(key)
        if tool is not None:
            self.set_tool(tool)
        elif not TOOL_BY_ID[self.session.tool].brush:
            return None
        elif key == "]":
            self.set_radius(self.brush.radius * 1.1)
        elif key == "[":
            self.set_radius(self.brush.radius / 1.1)
        return None

    def handle_event(self, kind: EventKind, screen_x: int, screen_y: int) -> None:
        if kind is EventKind.MOUSE_MOVE:
            self._update_hover(screen_x, screen_y)
        if self.session is None:
            return None
        if kind is EventKind.LMB_DOWN:
            self._on_lmb_down(screen_x, screen_y)
        elif kind is EventKind.MOUSE_MOVE:
            self._on_mouse_move(screen_x, screen_y)
        elif kind is EventKind.LMB_UP:
            self._on_lmb_up()
        return None

    def _on_lmb_down(self, x: int, y: int) -> None:
        session = self.session
        if session is None:
            return None

        tool = session.tool
        if tool == "view":
            return None

        hit = self._pick(x, y)
        if hit is None:
            return None

        if tool == "connect":
            return self._click_connect(hit)

        # Erase selects triangles; a brush smaller than one covers no vertex.
        if tool == "erase":
            if self._erase_hover is not None:
                self._erase_hover.hide()
            session.begin_stroke()
            target = session.target
            self._erase_centres = target.vs[target.fs].mean(axis=1)
            self._stamp_erase(session, hit)
            return self._request_render()

        active = self._brush_active(hit)
        if active.indices.size == 0 and tool != "patch":
            return None

        if tool == "grab":
            session.begin_stroke(
                anchor_world=active.hit_point,
                locked_indices=active.indices,
                locked_weights=active.weights,
            )
            if self._overlay is not None:
                self._overlay.set_drag_vector(active.hit_point, active.hit_point)
            return self._request_render()

        if tool == "patch":
            session.begin_stroke()
            self._stamp_patch(session, active)
            return self._request_render()

        session.begin_stroke()
        self._stamp_smooth(session, active)
        return self._request_render()

    def _on_mouse_move(self, x: int, y: int) -> None:
        session = self.session
        if session is None or not session.in_stroke:
            return None

        tool = session.tool
        if tool == "grab":
            self._step_grab(session, x, y)
            return None

        hit = self._pick(x, y)
        if hit is None:
            return None

        if tool == "erase":
            self._stamp_erase(session, hit)
            return self._request_render()

        active = self._brush_active(hit)
        if active.indices.size == 0:
            return None

        if tool == "smooth":
            self._stamp_smooth(session, active)
            return self._request_render()

        if tool == "patch":
            self._stamp_patch(session, active)
            return self._request_render()
        return None

    def _on_lmb_up(self) -> None:
        session = self.session
        if session is None or not session.in_stroke:
            return None
        if session.tool == "patch":
            self._commit_patch(session)
        elif session.tool == "erase":
            session.cancel_stroke()
        else:
            record = session.commit_stroke()
            if self._writer is not None:
                self._writer.write(session.target.vs)
            if self._geometry is not None:
                sync_model_vertices(self._geometry, session.target.vs)
            if record is not None:
                self._push_stroke_undo(session, record)
        if self._overlay is not None:
            self._overlay.clear_drag_vector()
        self._request_render()
        return None

    def _stamp_smooth(self, session: SculptSession, active: ActiveSet) -> None:
        target = session.target
        smooth_stamp(
            vs=target.vs,
            adjacency=target.adjacency,
            indices=active.indices,
            weights=active.weights,
            strength=self.smooth_strength,
        )
        if self._writer is not None:
            self._writer.write(target.vs)
        self._apply_tint(active.indices)

    def _step_grab(self, session: SculptSession, x: int, y: int) -> None:
        state = session.grab_state()
        if state is None:
            return None
        indices, weights, rest, anchor = state
        world_delta = self._screen_delta_to_world(x, y, anchor)
        if world_delta is None:
            return None

        target = session.target
        grab_apply(target.vs, indices, weights, rest, world_delta, strength=1.0)
        if self._writer is not None:
            self._writer.write(target.vs)
        if self._overlay is not None:
            self._overlay.set_drag_vector(anchor, anchor + world_delta)
        self._request_render()
        return None

    def _stamp_patch(self, session: SculptSession, active: ActiveSet) -> None:
        """Accumulate brushed vertices that lie on an open boundary; mark them up."""
        target = session.target
        boundary_mask = target.boundary_mask
        on_boundary = boundary_mask[active.indices]
        boundary_indices = active.indices[on_boundary]
        session.accumulate_patch(boundary_indices)
        painted = session.painted_boundary_indices()
        if painted.size > 0:
            self._apply_tint(painted)
        else:
            self._clear_tint()

    def _stamp_erase(self, session: SculptSession, hit: MeshHit) -> None:
        """Add the triangles under the brush to the selection and show them."""
        target = session.target
        selected = faces_under_brush(
            self._erase_centres, hit.world_position, self.brush.radius, hit.face
        )
        self._erase = selected if self._erase is None else self._erase | selected
        if self._erase_preview is not None:
            self._erase_preview.show(target.vs, target.fs[self._erase])
        return None

    def _clear_erase(self) -> None:
        self._erase = None
        for preview in (self._erase_preview, self._erase_hover):
            if preview is not None:
                preview.hide()
        return None

    def _hover_erase(self, hit: MeshHit) -> None:
        """Show the triangles a click at ``hit`` would select."""
        if self._erase_hover is None or self.session is None or hit.face < 0:
            return None
        target = self.session.target
        # Only faces around the brushed vertices, never every face per move.
        rows = [hit.face]
        active = self._brush_active(hit).indices
        if active.size:
            rows = np.union1d(rows, target.connect_index.around(active))
        rows = np.asarray(rows, dtype=np.int64)
        selected = faces_under_brush(
            target.vs[target.fs[rows]].mean(axis=1),
            hit.world_position,
            self.brush.radius,
            int(np.searchsorted(rows, hit.face)),
        )
        self._erase_hover.show(target.vs, target.fs[rows[selected]])
        return None

    def commit_erase(self) -> None:
        """Remove the faces selected with Erase, as one undo step."""
        geometry, session, selected = self._geometry, self.session, self._erase
        if geometry is None or session is None or selected is None:
            return None
        if not selected.any():
            return None

        target = session.target
        before = (target.vs.copy(), target.fs.copy())
        new_vs, new_fs, _ = remove_faces(target.vs, target.fs, selected)
        self._clear_erase()
        swap_geometry_topology(geometry, new_vs, new_fs)
        self.adopt_topology(geometry)
        self._push_topology_undo("Sculpt: erase", geometry, before, (new_vs, new_fs))
        if self._topology_callback is not None:
            self._topology_callback()
        return None

    @property
    def connect_picks(self) -> tuple[int, ...]:
        """Vertices picked with Connect, or the strip's last triangle."""
        return tuple(self._connect_triangle or self._connect_picks)

    def _snap_connect(self, hit: MeshHit | None) -> int:
        """Return the vertex Connect snaps to at ``hit``, -1 for none."""
        if hit is None or self.session is None:
            return -1
        target = self.session.target
        return target.connect_index.snap(
            target.vs, hit.face, hit.world_position, target.boundary_mask
        )

    def _show_connect(self, hit: MeshHit | None) -> None:
        """Draw the boundary, the picks and the triangle a click would add."""
        if self._connect_preview is None or self.session is None:
            return None
        snapped = self._snap_connect(hit)
        # Rebuilding the preview uploads the whole mesh, so skip unchanged states.
        state = (snapped, self.connect_picks)
        if state == self._connect_shown:
            return None
        self._connect_shown = state

        target = self.session.target
        index = target.connect_index
        base = self._connect_base(snapped)
        edges, ghost, valid = index.edges, None, True
        if base:
            edges = np.vstack([edges, [base]])
            if snapped >= 0:
                ghost = index.plan(target.vs, [*base, snapped]).row
                valid = ghost is not None
                if not valid:
                    ghost = np.array([*base, snapped])
        dots = base or self._connect_picks
        self._connect_preview.show(target.vs, edges, dots, ghost, valid, snapped)
        return None

    def _connect_base(self, snapped: int) -> list[int]:
        """Return the edge a triangle reaching ``snapped`` grows from, if any."""
        triangle = self._connect_triangle
        if triangle is None:
            return self._connect_picks if len(self._connect_picks) == 2 else []
        target = self.session.target
        index = target.connect_index
        faces = index.faces[index.around(triangle)]
        base = next_base_edge(target.vs, faces, triangle, snapped)
        return [] if base is None else list(base)

    def _redraw_connect(self) -> None:
        """Draw the boundary again when Connect is active, as no hover will."""
        if self.session is None or self.session.tool != "connect":
            return None
        self._connect_shown = None
        self._show_connect(None)
        return None

    def _say(self, message: str) -> None:
        if self._status_callback is not None:
            self._status_callback(message)
        return None

    def _click_connect(self, hit: MeshHit) -> None:
        """Pick the snapped vertex, adding a triangle once two are picked."""
        snapped = self._snap_connect(hit)
        picks = self.connect_picks
        if snapped < 0 or (picks and picks[-1] == snapped):
            return None
        base = self._connect_base(snapped)
        if not base:
            if not picks and not self._connect_hinted:
                self._connect_hinted = True
                self._say("Esc or a right click starts a new strip")
            self._connect_picks = [*picks, snapped]
        elif not self._commit_connect([*base, snapped]):
            return None
        self._connect_shown = None
        self._show_connect(hit)
        return self._request_render()

    def _commit_connect(self, picks: list[int]) -> bool:
        """Add the triangle through ``picks`` as one undo step."""
        geometry, session = self._geometry, self.session
        if geometry is None or session is None:
            return False
        target = session.target
        plan = target.connect_index.plan(target.vs, picks)
        if plan.row is None:
            self._say(plan.reason)
            return False

        row, flipped = plan.row, target.fs[plan.flip]
        swap_geometry_topology(
            geometry, target.vs, add_connection(target.fs, row, flipped)
        )
        self.adopt_topology(geometry)
        push_face_edit_undo(
            "Sculpt: connect",
            getattr(geometry, "uuid", None),
            partial(remove_connection, row=row, flipped=flipped),
            partial(add_connection, row=row, flipped=flipped),
            self._resolve_live,
            self._on_topology_swap(),
        )
        if len(flipped):
            self._say("Turned the smaller piece over so the windings agree")
        if self._topology_callback is not None:
            self._topology_callback()
        index = target.connect_index
        triangle = tuple(int(p) for p in picks)
        if next_base_edge(target.vs, index.faces[index.around(picks)], triangle, -1):
            self._connect_triangle = triangle
        return True

    def _clear_connect(self) -> bool:
        """Drop the picks and hide the preview; True when there were picks."""
        had_picks = bool(self.connect_picks)
        self._connect_picks = []
        self._connect_triangle = None
        self._connect_shown = None
        if self._connect_preview is not None:
            self._connect_preview.hide()
        return had_picks

    def clear_connect_picks(self) -> bool:
        """Drop the vertices picked with Connect.

        Returns
        -------
        bool
            True when there were picks to drop.
        """
        had_picks = self._clear_connect()
        if had_picks:
            self._redraw_connect()
            self._request_render()
        return had_picks

    def _commit_patch(self, session: SculptSession) -> None:
        painted = session.painted_boundary_indices()
        target = session.target
        if painted.size == 0:
            session.cancel_stroke()
            self._clear_tint()
            return None

        result = patch_touched_loops(target.vs, target.fs, painted)
        if result is None:
            session.cancel_stroke()
            self._clear_tint()
            return None

        new_vs, new_fs = result
        record = session.apply_topology_change(new_vs, new_fs)
        geometry = self._geometry
        if geometry is None:
            return None

        self._tint_active = False
        swap_geometry_topology(geometry, target.vs, target.fs)
        self._writer = PolyDataPointWriter(geometry._data)
        self._push_topology_undo(
            "Sculpt: patch",
            geometry,
            (record.before_vs, record.before_fs),
            (record.after_vs, record.after_fs),
        )
        if self._topology_callback is not None:
            self._topology_callback()
        return None

    def _update_hover(self, x: int, y: int) -> None:
        if self._overlay is None or self._renderer is None:
            return None
        hit = (
            self._pick(x, y)
            if (self._mesh_actor is not None and self.session is not None)
            else None
        )
        on_mesh = hit is not None
        if on_mesh:
            self._last_cursor_world = hit.world_position
        else:
            focal = np.asarray(
                self._renderer.GetActiveCamera().GetFocalPoint(), dtype=np.float64
            )
            self._last_cursor_world = focal
        pixels = self._world_radius_to_pixels(
            self._last_cursor_world, self.brush.radius
        )
        self._overlay.set_cursor_screen_position(x, y, on_mesh=on_mesh)
        self._overlay.set_cursor_radius(pixels)
        if self.session is not None and not self.session.in_stroke:
            tool = self.session.tool
            if self._erase_hover is not None:
                self._erase_hover.hide()
            if tool == "connect":
                self._clear_tint()
                self._show_connect(hit)
            elif tool == "erase" and hit is not None:
                self._clear_tint()
                self._hover_erase(hit)
            elif hit is None or tool == "view":
                self._clear_tint()
            elif tool == "patch":
                target = self.session.target
                active = self._brush_active(hit)
                if active.indices.size > 0:
                    on_boundary = target.boundary_mask[active.indices]
                    self._apply_tint(active.indices[on_boundary])
                else:
                    self._clear_tint()
            else:
                active = self._brush_active(hit)
                self._apply_tint(active.indices)
        self._request_render()
        return None

    def set_brush_overlay_visible(self, visible: bool) -> None:
        """Show or hide the cursor ring + surface tint (used by View tool)."""
        if self._overlay is not None:
            self._overlay.cursor_ring.SetVisibility(int(bool(visible)))
            if not visible:
                self._overlay.clear_drag_vector()
        if not visible:
            self._clear_tint()
        self._request_render()
        return None

    def refresh_cursor_radius(self) -> None:
        if self._overlay is None or self._renderer is None:
            return None

        if self._last_cursor_world is None:
            self._last_cursor_world = np.asarray(
                self._renderer.GetActiveCamera().GetFocalPoint(), dtype=np.float64
            )
        pixels = self._world_radius_to_pixels(
            self._last_cursor_world, self.brush.radius
        )
        self._overlay.set_cursor_radius(pixels)
        self._request_render()
        return None

    def _pick(self, x: int, y: int) -> MeshHit | None:
        if self._renderer is None or self._picker is None or self._mesh_actor is None:
            return None
        hit = pick_mesh(self._picker, self._renderer, x, y, self._mesh_actor)
        if hit is None or self._geometry is None:
            return hit
        # The picker counts the point cells drawn before the triangles.
        offset = self._geometry._data.GetVerts().GetNumberOfCells()
        return replace(hit, face=hit.face - offset)

    def _brush_active(self, hit: MeshHit) -> ActiveSet:
        if self.session is None:
            return ActiveSet.empty()
        target = self.session.target
        camera_pos = None
        normals = None

        # Back-face culling only applies to Grab. Smooth needs every vertex in
        # range so a tilted neighbour can't be silently dropped; Patch reads
        # boundary state which has no front/back notion.
        if self.session.tool == "grab" and self._renderer is not None:
            camera_pos = np.asarray(
                self._renderer.GetActiveCamera().GetPosition(), dtype=np.float64
            )
            normals = target.normals
        return brush_query(
            vs=target.vs,
            hit_point=hit.world_position,
            radius=self.brush.radius,
            vertex_normals=normals,
            camera_position=camera_pos,
        )

    def _screen_delta_to_world(
        self, cursor_x: int, cursor_y: int, anchor: np.ndarray
    ) -> np.ndarray | None:
        if self._renderer is None:
            return None
        self._renderer.SetWorldPoint(
            float(anchor[0]), float(anchor[1]), float(anchor[2]), 1.0
        )
        self._renderer.WorldToDisplay()
        anchor_display = self._renderer.GetDisplayPoint()
        self._renderer.SetDisplayPoint(
            float(cursor_x), float(cursor_y), float(anchor_display[2])
        )
        self._renderer.DisplayToWorld()
        world = self._renderer.GetWorldPoint()
        if abs(world[3]) < 1e-12:
            return None
        current = np.array([world[0], world[1], world[2]], dtype=np.float64) / world[3]
        return current - anchor

    def _world_radius_to_pixels(
        self, world_point: np.ndarray, world_radius: float
    ) -> float:
        if self._renderer is None:
            return 24.0
        camera = self._renderer.GetActiveCamera()
        view_up = np.asarray(camera.GetViewUp(), dtype=np.float64)
        direction = np.asarray(camera.GetDirectionOfProjection(), dtype=np.float64)
        right = np.cross(direction, view_up)
        norm = float(np.linalg.norm(right))
        if norm < 1e-12:
            return 24.0
        right /= norm
        p1 = np.asarray(world_point, dtype=np.float64)
        p2 = p1 + right * float(world_radius)
        self._renderer.SetWorldPoint(float(p1[0]), float(p1[1]), float(p1[2]), 1.0)
        self._renderer.WorldToDisplay()
        d1 = self._renderer.GetDisplayPoint()
        self._renderer.SetWorldPoint(float(p2[0]), float(p2[1]), float(p2[2]), 1.0)
        self._renderer.WorldToDisplay()
        d2 = self._renderer.GetDisplayPoint()
        return float(np.hypot(d2[0] - d1[0], d2[1] - d1[1]))

    def _apply_tool_color(self, tool: str) -> None:
        spec = TOOL_BY_ID.get(tool)
        rgb: tuple[float, float, float] = spec.color if spec else (1.0, 1.0, 1.0)
        self._tint_color = rgb
        if self._overlay is not None:
            self._overlay.set_tool_color(rgb)
        return None

    def _initial_tool(self) -> str:
        if self.session is not None and self.session.tool in TOOL_BY_ID:
            return self.session.tool
        return "view"

    def _push_stroke_undo(
        self, session: SculptSession, record: "PositionRecord"
    ) -> None:
        from ..undo import STACK

        uuid = getattr(self._geometry, "uuid", None)
        # Capture the render trigger now: the global undo outlives sculpt mode,
        # and unbind_renderer nulls _render_callback. Without this, an undo fired
        # after leaving sculpt mode swaps the data but never repaints.
        render = self._render_callback
        indices = record.indices
        before = record.before_positions
        after = record.after_positions

        def apply(positions: np.ndarray):
            geom = self._resolve_live(uuid)
            if geom is None or indices.size == 0:
                return None

            if self._geometry is geom and self.session is not None:
                # Still the active mesh: drive the live session target + writer.
                vs = self.session.target.vs
                if vs.shape[0] <= int(indices.max()):
                    return None
                vs[indices] = positions
                self.session.target.invalidate_normals()
                writer = self._writer
            else:
                # Detached, or replaced by a restored copy under the same uuid:
                # edit the live mesh's own points so undo lands on what is shown.
                vs = np.ascontiguousarray(geom.points, dtype=np.float64)
                if vs.shape[0] <= int(indices.max()):
                    return None
                vs[indices] = positions
                writer = PolyDataPointWriter(geom._data)

            if writer is not None:
                writer.write(vs)
            sync_model_vertices(geom, vs)
            if render is not None:
                render()
            return None

        STACK.push_pair(
            f"Sculpt: {session.tool}",
            undo=lambda: apply(before),
            redo=lambda: apply(after),
        )
        return None

    def _push_topology_undo(
        self,
        label: str,
        geometry: "Geometry",
        before: tuple[np.ndarray, np.ndarray],
        after: tuple[np.ndarray, np.ndarray],
    ) -> None:
        push_topology_undo(
            label,
            getattr(geometry, "uuid", None),
            before,
            after,
            self._resolve_live,
            self._on_topology_swap(),
        )
        return None

    def _on_topology_swap(self) -> Callable[["Geometry"], None]:
        """Return what undo and redo call after swapping a geometry's mesh."""
        # Capture the render trigger now; see _push_stroke_undo for why the
        # controller's live callback is unreliable once sculpt mode is gone.
        render = self._topology_callback or self._render_callback

        def on_swap(swapped: "Geometry") -> None:
            self.adopt_topology(swapped)
            self._tint_active = False
            if self._geometry is swapped:
                self._redraw_connect()
            if render is not None:
                render()
            return None

        return on_swap

    def adopt_topology(self, geometry: "Geometry") -> None:
        """Take a new mesh of the sculpted geometry into the session.

        Parameters
        ----------
        geometry : Geometry
            Geometry whose mesh was replaced; ignored unless it is the one
            being sculpted.
        """
        if self._geometry is not geometry:
            return None
        if self.session is not None:
            self.session.target.replace_topology(*read_geometry_arrays(geometry))
        self._clear_erase()
        self._clear_connect()
        self._writer = PolyDataPointWriter(geometry._data)
        return None

    def _request_render(self) -> None:
        if self._render_callback is not None:
            self._render_callback()
