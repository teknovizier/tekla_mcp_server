"""
Per-call context for drawing object tools: the open drawing, its sheet, handles and lookups.

A `DrawingSession` is created fresh in each tool call (TeklaDrawingHandler is not a
singleton, see AGENTS.md) and holds everything the reflection core needs:
- `handles`: lazy {handle: object} index over the open drawing,
- `ctx`: JSON -> .NET conversion context with handles, model GUIDs and the
  `$drawing` / `$sheet` tokens,
- view lookup by `view_key` (the same keys `get_drawing_views` returns).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from tekla_mcp_server.init import logger
from tekla_mcp_server.tekla.drawing_api import (
    ConversionContext,
    HandleIndex,
    object_handle,
    object_id,
    set_path,
    to_json,
)
from tekla_mcp_server.tekla.wrappers.drawing import TeklaDrawing
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.wrappers.view import TeklaDrawingView


def _identifier_for_guid(guid: str) -> Any:
    model_obj = TeklaModel().get_object_by_guid(guid)
    return model_obj.Identifier if model_obj is not None else None


class DrawingSession:
    """Context for one tool call that works on the open drawing."""

    def __init__(self) -> None:
        self.handler = TeklaDrawingHandler()
        self.drawing: TeklaDrawing = self.handler.require_active_drawing()
        self.sheet = self.drawing.drawing.GetSheet()
        if self.sheet is None:
            raise RuntimeError("Failed to get the sheet of the open drawing.")
        self.handles = HandleIndex(self.sheet)
        self.ctx = ConversionContext(
            handles=self.handles,
            identifier_for_guid=_identifier_for_guid,
            specials={"$drawing": self.drawing.drawing, "$sheet": self.sheet},
        )
        self._views: dict[str, TeklaDrawingView] | None = None

    def views(self) -> dict[str, TeklaDrawingView]:
        """
        Views of the open drawing by key, the sheet included.

        Returns:
            {view_key: TeklaDrawingView}
        """
        if self._views is None:
            self._views = self.handler.index_views_by_key()
        return self._views

    def view(self, view_key: str) -> TeklaDrawingView:
        """
        One view by key.

        Args:
            view_key: Key from `get_drawing_views`.

        Returns:
            The view wrapper.

        Raises:
            ValueError: If the key is unknown.
        """
        view = self.views().get(view_key)
        if view is None:
            raise ValueError(f"No view with key '{view_key}'. Use `get_drawing_views` to list available keys.")
        return view

    def views_or_all(self, view_keys: Iterable[str]) -> list[TeklaDrawingView]:
        """
        The named views, or every view (sheet first) when none are named.

        Args:
            view_keys: Keys from `get_drawing_views`, may be empty.

        Returns:
            View wrappers.
        """
        keys = list(view_keys)
        if not keys:
            return list(self.views().values())
        return [self.view(k) for k in keys]

    def key_of_view(self, view: Any) -> str | None:
        """
        The `view_key` of a raw view object (e.g. from `obj.GetView()`).

        Args:
            view: A View or the sheet.

        Returns:
            Its key, or None when it is not a view of the open drawing.
        """
        if view is None:
            return None
        wanted = object_id(view)
        for key, wrapper in self.views().items():
            if wanted is not None and object_id(wrapper.view) == wanted:
                return key
        return None

    def commit(self, what: str) -> None:
        """
        Commit drawing changes, raising when Tekla refuses.

        Args:
            what: Short description for the error message.
        """
        if not self.drawing.commit_changes():
            raise RuntimeError(f"CommitChanges() failed after {what}. The drawing editor may not show the change.")


def view_scale(view: Any) -> float:
    """
    Scale of a view (1.0 for the sheet or when unknown).

    View coordinates are model mm in the view plane, so a paper distance is
    `paper_mm * scale` in view units.

    Args:
        view: A View or the sheet ContainerView (e.g. `obj.GetView()`).

    Returns:
        The scale factor (50.0 for a 1:50 view).
    """
    try:
        if view is None or bool(getattr(view, "IsSheet", False)):
            return 1.0
        return float(view.Attributes.Scale)
    except Exception as e:
        logger.debug("view_scale failed for %s: %s", type(view).__name__, e)
        return 1.0


def apply_paths(obj: Any, values: Mapping[str, Any], ctx: ConversionContext) -> tuple[dict[str, Any], dict[str, str]]:
    """
    Set several dotted member paths on one object.

    Args:
        obj: Object to change (not yet modified in Tekla).
        values: {path: JSON value}.
        ctx: Conversion lookups.

    Returns:
        ({path: value read back}, {path: error message})
    """
    applied: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for path, value in values.items():
        try:
            applied[path] = to_json(set_path(obj, path, value, ctx))
        except Exception as e:
            errors[path] = str(e)
    return applied, errors


def describe_object(obj: Any, view_key: str | None = None) -> dict[str, Any]:
    """
    Minimal identity of a drawing object for tool results.

    Args:
        obj: A drawing object.
        view_key: Key of the view it sits in, when known.

    Returns:
        {'handle', 'type', 'view_key'?}
    """
    info: dict[str, Any] = {"handle": object_handle(obj), "type": str(obj.GetType().Name)}
    if view_key is not None:
        info["view_key"] = view_key
    return info
