"""
Module for Tekla DrawingHandler wrapper.
"""

from __future__ import annotations

from tekla_mcp_server.init import logger
from tekla_mcp_server.tekla.loader import ContainerView, DrawingHandler, DrawingObject, DrawingView
from tekla_mcp_server.tekla.interop import to_array_list

from tekla_mcp_server.tekla.wrappers.drawing import TeklaDrawing, wrap_drawings
from tekla_mcp_server.tekla.wrappers.view import TeklaDrawingView


class TeklaDrawingHandler:
    """
    A thin wrapper around a Tekla Structures DrawingHandler object.

    NOTE: Not a singleton - creates a fresh DrawingHandler per instance,
    matching the original `get_drawing_handler()` semantics.
    """

    def __init__(self) -> None:
        """
        Create a `DrawingHandler` and check the connection.

        Raises:
            ConnectionError: If not connected to Tekla
        """
        self._handler = DrawingHandler()
        if not self._handler.GetConnectionStatus():
            raise ConnectionError("Not connected to Tekla")

    @property
    def handler(self) -> DrawingHandler:
        """Returns the underlying DrawingHandler instance."""
        return self._handler

    def get_connection_status(self) -> bool:
        """
        Check if the connection to Tekla is still active.

        Returns:
            True if connected
        """
        return self._handler.GetConnectionStatus()

    def get_active_drawing(self) -> TeklaDrawing | None:
        """
        Return the active drawing, or None if none is open.

        Returns:
            Active drawing or None
        """
        drawing = self._handler.GetActiveDrawing()
        return TeklaDrawing(drawing) if drawing is not None else None

    def require_active_drawing(self) -> TeklaDrawing:
        """
        Return the active drawing, or raise RuntimeError if none is open.

        Returns:
            Active drawing

        Raises:
            RuntimeError: If no drawing is open.
        """
        drawing = self.get_active_drawing()
        if drawing is None:
            raise RuntimeError("No drawing is currently open.")
        return drawing

    def set_active_drawing(self, drawing: TeklaDrawing) -> bool:
        """
        Open a drawing in the drawing editor.

        Args:
            drawing: Drawing to open

        Returns:
            True on success
        """
        try:
            return self._handler.SetActiveDrawing(drawing.drawing)
        except Exception as e:
            active = self._handler.GetActiveDrawing()
            if active is not None and active.GetIdentifier().Equals(drawing.drawing.GetIdentifier()):
                logger.warning("SetActiveDrawing raised but the drawing is open: %s", e)
                return True
            raise

    def close_active_drawing(self, save: bool = True) -> bool:
        """
        Close the active drawing.

        Args:
            save: Save before closing

        Returns:
            True on success
        """
        return self._handler.CloseActiveDrawing(save)

    def save_active_drawing(self) -> bool:
        """
        Save the active drawing.

        Returns:
            True on success
        """
        return self._handler.SaveActiveDrawing()

    def issue_drawing(self, drawing: TeklaDrawing) -> bool:
        """
        Issue the drawing.

        Args:
            drawing: Target drawing

        Returns:
            True on success
        """
        return self._handler.IssueDrawing(drawing.drawing)

    def unissue_drawing(self, drawing: TeklaDrawing) -> bool:
        """
        Unissue the drawing.

        Args:
            drawing: Target drawing

        Returns:
            True on success
        """
        return self._handler.UnissueDrawing(drawing.drawing)

    def update_drawing(self, drawing: TeklaDrawing) -> bool:
        """
        Update the drawing.

        Args:
            drawing: Target drawing

        Returns:
            True on success
        """
        return self._handler.UpdateDrawing(drawing.drawing)

    def get_all_drawings(self) -> list[TeklaDrawing]:
        """
        Return all drawings in the model.

        Returns:
            All drawings
        """
        return wrap_drawings(self._handler.GetDrawings())

    def find_drawings_by_marks(self, marks: list[str]) -> tuple[list[TeklaDrawing], list[str]]:
        """
        Look up drawings by marks without failing on marks that have no drawing.

        Args:
            marks: Drawing marks to look up

        Returns:
            Tuple of (matching drawings, requested marks with no drawing, each once in request order)
        """
        mark_set = set(marks)
        result = [d for d in self.get_all_drawings() if d.mark in mark_set]
        found = {d.mark for d in result}
        missing = [m for m in dict.fromkeys(marks) if m not in found]
        return result, missing

    def get_drawings_by_marks(self, marks: list[str] | None = None) -> list[TeklaDrawing]:
        """
        Get drawings by marks, or from the current selection if marks is None.

        Args:
            marks: Drawing marks to look up, or None to use the Document Manager selection

        Returns:
            The matching drawings, none for an empty `marks` (never the selection)

        Raises:
            ValueError: If nothing is selected, or if any requested mark has no drawing
        """
        if marks is None:
            result = wrap_drawings(self._handler.GetDrawingSelector().GetSelected())
            if not result:
                raise ValueError("No drawings found or selected")
            return result
        result, missing = self.find_drawings_by_marks(marks) if marks else ([], [])
        # Refuse a partial match so a mistyped mark is never skipped silently
        if missing:
            raise ValueError(f"Drawing(s) not found: {missing}. Use `get_drawings` to list valid marks.")
        return result

    def get_drawing_views(self, sheet: ContainerView | None = None) -> list[TeklaDrawingView]:
        """
        Return all DrawingView objects from the active drawing's sheet.

        Args:
            sheet: Optional pre-retrieved sheet. Avoids an extra GetSheet() call.

        Returns:
            List of TeklaDrawingView wrappers.

        Raises:
            RuntimeError: If no drawing is open or the sheet cannot be obtained.
        """
        if sheet is None:
            drawing = self._handler.GetActiveDrawing()
            if drawing is None:
                raise RuntimeError("No drawing is currently open.")
            sheet = drawing.GetSheet()
            if sheet is None:
                raise RuntimeError("Failed to get sheet for active drawing.")

        # Sheet view first so callers always get a consistent index[0] for it
        result: list[TeklaDrawingView] = [TeklaDrawingView(sheet)]
        views_enum = sheet.GetViews()
        while views_enum.MoveNext():
            view = views_enum.Current
            if isinstance(view, DrawingView):
                result.append(TeklaDrawingView(view))
        return result

    def index_views_by_key(self) -> dict[str, TeklaDrawingView]:
        """
        Return {view_key: TeklaDrawingView} for all views in the active drawing.

        Returns:
            Views keyed by `view_key`
        """
        return {v.view_key: v for v in self.get_drawing_views()}

    def get_view_by_key(self, view_key: str) -> TeklaDrawingView:
        """
        Return the TeklaDrawingView matching view_key, or raise ValueError.

        Args:
            view_key: Key of the view

        Returns:
            Matching view

        Raises:
            ValueError: If no view in the active drawing has `view_key`.
        """
        view = self.index_views_by_key().get(view_key)
        if view is None:
            raise ValueError(f"No view found with key '{view_key}'. Use `get_drawing_views` to list available keys.")
        return view

    def select_drawing_objects(self, objects: list[DrawingObject]) -> bool:
        """
        Select the given drawing objects in the active drawing.

        Args:
            objects: Drawing objects to select

        Returns:
            True on success
        """
        return self._handler.GetDrawingObjectSelector().SelectObjects(to_array_list(objects), False)

    def clear_drawing_selection(self) -> None:
        """
        Unselect everything in the active drawing.
        """
        self._handler.GetDrawingObjectSelector().UnselectAllObjects()

    def get_selected_drawing_objects(self) -> list[DrawingObject]:
        """
        Get the drawing objects currently selected in the active drawing.

        Returns:
            Selected drawing objects, empty if nothing is selected
        """
        enumerator = self._handler.GetDrawingObjectSelector().GetSelected()
        selected = []
        while enumerator.MoveNext():
            selected.append(enumerator.Current)
        return selected

    def unselect_drawing_objects(self, objects: list[DrawingObject]) -> bool:
        """
        Unselect the given drawing objects in the active drawing.

        Args:
            objects: Drawing objects to unselect

        Returns:
            True on success
        """
        return self._handler.GetDrawingObjectSelector().UnselectObjects(to_array_list(objects))
