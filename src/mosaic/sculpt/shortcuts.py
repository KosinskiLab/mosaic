"""Qt event filter that intercepts sculpt-mode shortcuts before VTK sees them.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

from typing import TYPE_CHECKING

from qtpy.QtCore import QEvent, QObject, Qt
from qtpy.QtGui import QKeyEvent, QWheelEvent

from .session import TOOLS

if TYPE_CHECKING:
    from ..widgets.sculpt_palette_hud import SculptPaletteHUD
    from .controller import SculptController
    from .mode import SculptMode

__all__ = ["SculptShortcutFilter"]


_TOOL_FOR_KEY = {Qt.Key(ord(t.hotkey)): t.id for t in TOOLS}


class SculptShortcutFilter(QObject):
    """Eats keys and Shift+Wheel intended for sculpt actions on the vtk widget."""

    def __init__(
        self,
        controller: "SculptController",
        mode: "SculptMode | None" = None,
        sculpt_hud: "SculptPaletteHUD | None" = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._mode = mode
        self._hud = sculpt_hud

    def _sync_radius(self) -> None:
        if self._hud is not None:
            self._hud.set_radius(self._controller.brush.radius)

    def _set_tool(self, tool: str) -> None:
        if self._mode is not None:
            self._mode.toggle_tool(tool)
            return None
        # Fallback for tests that exercise the filter without a mode object.
        session = self._controller.session
        if session is not None and session.tool == tool:
            tool = "view"
        if self._hud is not None:
            self._hud.set_tool(tool)
        if self._controller.session is not None:
            self._controller.set_tool(tool)
        return None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Type.ShortcutOverride:
            return self._on_shortcut_override(event)
        if etype == QEvent.Type.KeyPress:
            return self._on_key(event)
        if etype == QEvent.Type.Wheel:
            return self._on_wheel(event)
        return False

    def _on_shortcut_override(self, event: QKeyEvent) -> bool:
        # The gui-level Escape shortcut fires before any key press reaches this
        # filter, unless the override is accepted here.
        if event.key() != Qt.Key.Key_Escape:
            return False
        if not self._controller.clear_connect_picks():
            return False
        event.accept()
        return True

    def _on_key(self, event: QKeyEvent) -> bool:
        key = event.key()

        # Without Connect picks, Escape bubbles to the gui-level shortcut that
        # requests viewing mode.
        if key == Qt.Key.Key_Escape:
            return self._controller.clear_connect_picks()

        tool: str | None = _TOOL_FOR_KEY.get(key)
        if tool is not None:
            self._set_tool(tool)
            return True

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._controller.commit_erase()
            return True

        if key == Qt.Key.Key_BracketLeft:
            self._controller.handle_hotkey("[")
            self._sync_radius()
            return True
        if key == Qt.Key.Key_BracketRight:
            self._controller.handle_hotkey("]")
            self._sync_radius()
            return True

        return True

    def _on_wheel(self, event: QWheelEvent) -> bool:
        if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            return False
        delta = event.angleDelta().y()
        if delta == 0:
            return False
        if delta > 0:
            self._controller.handle_hotkey("]")
        else:
            self._controller.handle_hotkey("[")
        self._sync_radius()
        return True
