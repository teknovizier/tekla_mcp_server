"""
Generic drawing object tools: handles, selection, attributes, move, arrange, insert, API browser.

Every drawing object gets a handle ('Text_48211') that stays valid while the drawing
is open. With a handle, any object can be read, changed by dotted attribute path,
moved or deleted - the attribute classes of the whole Tekla.Structures.Drawing
namespace are reached this way instead of one tool per type.
"""

from typing import Annotated, Any, Literal

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import Field

from tekla_mcp_server.drawing_layout import resolve_overlaps, wildcard_match
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import StringFilterOption
from tekla_mcp_server.tekla.drawing_api import (
    construct,
    describe_type,
    dump_members,
    find_type,
    get_path,
    method_signature,
    object_bbox,
    object_geometry,
    object_handle,
    move_relative,
    resolve_constructor,
    search_types,
    to_json,
)
from tekla_mcp_server.tekla.drawing_session import DrawingSession, apply_paths, describe_object, view_scale
from tekla_mcp_server.tekla.drawing_utils import categorize_drawing_object, extract_annotation_content, matches_string_filter
from tekla_mcp_server.tekla.filter_builder import to_filter_option
from tekla_mcp_server.tekla.loader import DrawingModelObject, LeaderLine
from tekla_mcp_server.utils import mcp_handler

drawing_objects_provider = LocalProvider()

ObjectCategory = Literal["marks", "dimensions", "text", "graphics", "other"]


def _content(obj: Any, category: str) -> Any:
    if category not in ("marks", "text", "dimensions"):
        return None
    info = extract_annotation_content(obj, category, None)
    return info.get("content", info.get("value"))


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_drawing_objects(
    view_keys: Annotated[list[str], Field(description="View keys (from `get_drawing_views`). All views, sheet included, when empty")] = [],
    categories: Annotated[list[ObjectCategory], Field(description="Object categories to list. All when empty")] = [],
    type_pattern: Annotated[str | None, Field(description="Only types whose name matches, e.g. 'LevelMark' or '*Dimension*'")] = None,
    content_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter on mark/text content, same shape as `get_drawings` filters")] = None,
    include_geometry: Annotated[bool, Field(description="Add insertion point and bounding box (view coordinates)")] = True,
    limit: Annotated[int, Field(description="Max objects in the list", ge=1)] = 200,
) -> ToolResult:
    """
    List drawing objects with their handles, for use by every other drawing object tool.

    Each item has `handle`, `type`, `category`, `view_key`, `content` (marks, text, dimension value)
    and, with `include_geometry`, `insertion_point` and `bbox` [x0, y0, x1, y1].
    Coordinates are in the view's own system: model mm in the view plane (paper mm on the sheet).
    Handles stay valid while the drawing is open.
    """
    session = DrawingSession()
    filter_option = to_filter_option(content_filter, StringFilterOption) if content_filter is not None else None
    wanted = set(categories)

    items: list[dict[str, Any]] = []
    total = 0
    for view in session.views_or_all(view_keys):
        objects = view.get_all_objects()
        if objects is None:
            logger.warning("get_drawing_objects: failed to enumerate view '%s'", view.view_key)
            continue
        for obj in objects:
            category = categorize_drawing_object(obj)
            # The sheet aggregates its views' objects - keep only what sits on the sheet itself
            if view.is_sheet and category not in ("text", "graphics", "other"):
                continue
            if view.is_sheet and session.key_of_view(obj.GetView()) not in (None, view.view_key):
                continue
            if wanted and category not in wanted:
                continue
            type_name = str(obj.GetType().Name)
            if type_pattern and not wildcard_match(type_name, type_pattern):
                continue
            # Part/bolt representations and leader lines are 'other' too - `get_view_objects`
            # lists model objects, so keep them out unless asked for by type
            if not type_pattern and isinstance(obj, (DrawingModelObject, LeaderLine)):
                continue
            content = _content(obj, category)
            if filter_option is not None and not matches_string_filter(str(content or ""), filter_option):
                continue
            total += 1
            if len(items) >= limit:
                continue
            item = {"handle": object_handle(obj), "type": type_name, "category": category, "view_key": view.view_key}
            if content is not None:
                item["content"] = content
            if include_geometry:
                item.update(object_geometry(obj))
            items.append(item)

    return ToolResult(structured_content={"status": "success", "total_count": total, "returned_count": len(items), "objects": items, "limit": limit, "has_more": total > len(items)})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_selected_drawing_objects(
    include_geometry: Annotated[bool, Field(description="Add insertion point and bounding box (view coordinates)")] = True,
) -> ToolResult:
    """
    Return what the user has selected in the open drawing, with handles.

    Lets a person point at objects in Tekla and then ask for a change to "these".
    """
    session = DrawingSession()
    enum = session.handler.handler.GetDrawingObjectSelector().GetSelected()
    items: list[dict[str, Any]] = []
    while enum.MoveNext():
        obj = enum.Current
        if obj is None:
            continue
        category = categorize_drawing_object(obj)
        item = describe_object(obj, session.key_of_view(obj.GetView()))
        item["category"] = category
        content = _content(obj, category)
        if content is not None:
            item["content"] = content
        if include_geometry:
            item.update(object_geometry(obj))
        items.append(item)
    return ToolResult(structured_content={"status": "success", "count": len(items), "objects": items})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def select_drawing_objects(
    handles: Annotated[list[str], Field(description="Handles to select (from `get_drawing_objects`)")] = [],
    replace_selection: Annotated[bool, Field(description="Clear the current selection first")] = True,
) -> ToolResult:
    """
    Highlight drawing objects in the open drawing so the user can check them. Pass no handles to clear the selection.
    """
    session = DrawingSession()
    selector = session.handler.handler.GetDrawingObjectSelector()
    if replace_selection or not handles:
        selector.UnselectAllObjects()
    found, missing = session.handles.resolve(handles)
    ok = session.handler.select_drawing_objects(list(found.values())) if found else True
    status = "success" if ok and not missing else "partial" if found else ("success" if not handles else "error")
    return ToolResult(structured_content={"status": status, "selected": list(found), "missing": missing})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def save_drawing() -> ToolResult:
    """
    Save the open drawing without closing it.
    """
    handler = DrawingSession().handler
    if not handler.save_active_drawing():
        raise RuntimeError("SaveActiveDrawing() failed.")
    return ToolResult(structured_content={"status": "success"})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_drawing_object_attributes(
    handles: Annotated[list[str], Field(description="Handles (from `get_drawing_objects`)", min_length=1)],
    path: Annotated[str, Field(description="Member path to dump, e.g. 'Attributes' or 'Attributes.Font'")] = "Attributes",
    depth: Annotated[int, Field(description="Levels of nested attribute objects to expand", ge=0, le=4)] = 2,
) -> ToolResult:
    """
    Dump an object's attribute tree as JSON, to find the paths `set_drawing_object_attributes` takes.

    Enums come back as names, points as {x, y, z}, nested attribute classes as objects.
    """
    session = DrawingSession()
    found, missing = session.handles.resolve(handles)
    results: dict[str, Any] = {}
    for handle, obj in found.items():
        try:
            value = get_path(obj, path)
            results[handle] = {
                "type": str(obj.GetType().Name),
                "value": dump_members(value, depth) if value is not None and hasattr(value, "GetType") and not isinstance(value, (str, int, float, bool)) else to_json(value),
            }
        except Exception as e:
            results[handle] = {"error": str(e)}
    return ToolResult(structured_content={"status": "success" if not missing else "partial", "path": path, "objects": results, "missing": missing})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_drawing_object_attributes(
    handles: Annotated[list[str], Field(description="Handles of the objects to change", min_length=1)],
    values: Annotated[
        dict[str, Any],
        Field(description="{member path: value}, e.g. {'Attributes.Font.Height': 3.5, 'Attributes.Frame.Type': 'Rectangular', 'TextString': 'NOTE 1'}"),
    ],
    dry_run: Annotated[bool, Field(description="Resolve the objects and paths but change nothing")] = False,
) -> ToolResult:
    """
    Change any public member of drawing objects by dotted path, then Modify() and commit.

    Values are converted to the member's type: enums by name, points as {x, y}, a string for an
    attributes class loads that saved settings file, '@handle' refers to another object.
    Use `get_drawing_object_attributes` first to see the paths. Each value is read back and
    reported, so a value Tekla ignored is visible.

    ## EXAMPLES
    # Bigger, red mark text
    {"handles": ["Mark_9921"], "values": {"Attributes.Text.Font.Height": 3.0, "Attributes.Text.Font.Color": "Red"}}
    """
    if not values:
        raise ValueError("values is required")
    session = DrawingSession()
    found, missing = session.handles.resolve(handles)
    results: list[dict[str, Any]] = []
    changed = 0
    for handle, obj in found.items():
        if dry_run:
            readable = {}
            for p in values:
                try:
                    readable[p] = to_json(get_path(obj, p))
                except Exception as e:
                    readable[p] = f"error: {e}"
            results.append({"handle": handle, "status": "dry_run", "current": readable})
            continue
        applied, errors = apply_paths(obj, values, session.ctx)
        modified = bool(obj.Modify()) if applied else False
        if modified:
            changed += 1
        mismatches = {
            p: {"requested": values[p], "actual": applied[p]}
            for p in applied
            if isinstance(values[p], (int, float, str, bool)) and str(applied[p]).lower() != str(values[p]).lower() and applied[p] != values[p]
        }
        entry: dict[str, Any] = {"handle": handle, "status": "success" if modified and not errors else "partial" if modified else "error", "applied": applied}
        if errors:
            entry["errors"] = errors
        if mismatches:
            entry["not_applied_by_tekla"] = mismatches
        if applied and not modified:
            entry["message"] = "Modify() returned False"
        results.append(entry)

    if changed:
        session.commit(f"changing {changed} object(s)")
    ok = sum(1 for r in results if r["status"] in ("success", "dry_run"))
    status = "success" if ok == len(handles) else "partial" if ok or changed else "error"
    return ToolResult(structured_content={"status": status, "dry_run": dry_run, "changed": changed, "results": results, "missing": missing})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def delete_drawing_objects(
    handles: Annotated[list[str], Field(description="Handles of the objects to delete", min_length=1)],
    dry_run: Annotated[bool, Field(description="Only report what would be deleted")] = False,
) -> ToolResult:
    """
    Delete drawing objects by handle (marks, text, dimensions, graphics, symbols, views, ...).
    """
    session = DrawingSession()
    found, missing = session.handles.resolve(handles)
    deleted: list[str] = []
    failed: list[str] = []
    for handle, obj in found.items():
        if dry_run:
            continue
        try:
            (deleted if obj.Delete() else failed).append(handle)
        except Exception as e:
            logger.warning("Delete() raised for %s: %s", handle, e)
            failed.append(handle)
    if deleted:
        session.commit(f"deleting {len(deleted)} object(s)")
    status = "success" if not failed and not missing else "partial" if deleted or dry_run else "error"
    return ToolResult(structured_content={"status": status, "dry_run": dry_run, "would_delete" if dry_run else "deleted": list(found) if dry_run else deleted, "failed": failed, "missing": missing})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def move_annotations(
    handles: Annotated[list[str], Field(description="Handles of marks, text, dimensions or symbols to move", min_length=1)],
    dx: Annotated[float, Field(description="Offset in X")] = 0.0,
    dy: Annotated[float, Field(description="Offset in Y")] = 0.0,
    units: Annotated[Literal["paper", "view"], Field(description="'paper' = mm on the printed sheet (scaled by each view's scale), 'view' = view coordinates")] = "paper",
) -> ToolResult:
    """
    Move annotations by an offset.
    """
    if dx == 0 and dy == 0:
        raise ValueError("dx or dy must be non-zero")
    session = DrawingSession()
    found, missing = session.handles.resolve(handles)
    moved: list[str] = []
    failed: list[str] = []
    for handle, obj in found.items():
        factor = view_scale(obj.GetView()) if units == "paper" else 1.0
        try:
            (moved if move_relative(obj, dx * factor, dy * factor) else failed).append(handle)
        except Exception as e:
            logger.warning("move failed for %s: %s", handle, e)
            failed.append(handle)
    if moved:
        session.commit(f"moving {len(moved)} object(s)")
    status = "success" if not failed and not missing else "partial" if moved else "error"
    return ToolResult(structured_content={"status": status, "moved": moved, "failed": failed, "missing": missing})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def arrange_marks(
    view_keys: Annotated[list[str], Field(description="Views to tidy (from `get_drawing_views`). All model views when empty")] = [],
    gap: Annotated[float, Field(description="Clear distance to keep between marks, paper mm", ge=0)] = 1.0,
    max_shift: Annotated[float, Field(description="Largest move per mark, paper mm", gt=0)] = 20.0,
    avoid_categories: Annotated[list[ObjectCategory], Field(description="Other annotations marks must not cover")] = ["text", "dimensions"],
    dry_run: Annotated[bool, Field(description="Only report the planned moves")] = False,
) -> ToolResult:
    """
    Move overlapping marks apart with the smallest moves that clear them.

    Works per view on bounding boxes: marks that overlap another mark or an avoided annotation
    are nudged up, down, sideways or diagonally in growing steps until clear (up to `max_shift`).
    Marks that cannot be cleared are reported, not moved. Run `check_drawing_collisions` after.
    """
    session = DrawingSession()
    views = [v for v in session.views_or_all(view_keys) if not v.is_sheet]
    avoid = set(avoid_categories)
    report: list[dict[str, Any]] = []
    total_moved = 0
    for view in views:
        objects = view.get_all_objects() or []
        scale = view_scale(view.view)
        movable: dict[str, tuple[float, float, float, float]] = {}
        fixed: list[tuple[float, float, float, float]] = []
        by_handle: dict[str, Any] = {}
        for obj in objects:
            category = categorize_drawing_object(obj)
            box = object_bbox(obj)
            if box is None:
                continue
            if category == "marks" and str(obj.GetType().Name) in ("Mark", "MarkSet"):
                handle = object_handle(obj)
                if handle is not None:
                    movable[handle] = box
                    by_handle[handle] = obj
            elif category in avoid:
                fixed.append(box)
        moves = resolve_overlaps(movable, fixed, gap=gap * scale, step=max(gap, 1.0) * scale, max_shift=max_shift * scale)
        overlapping_after = []
        moved_here = []
        for handle, (mx, my) in moves.items():
            if dry_run:
                moved_here.append({"handle": handle, "dx_paper": round(mx / scale, 2), "dy_paper": round(my / scale, 2)})
                continue
            if move_relative(by_handle[handle], mx, my):
                moved_here.append({"handle": handle, "dx_paper": round(mx / scale, 2), "dy_paper": round(my / scale, 2)})
            else:
                overlapping_after.append(handle)
        total_moved += 0 if dry_run else len(moved_here)
        report.append({"view_key": view.view_key, "marks": len(movable), "moves": moved_here, "failed": overlapping_after})
    if total_moved:
        session.commit(f"arranging {total_moved} mark(s)")
    return ToolResult(structured_content={"status": "success", "dry_run": dry_run, "moved": total_moved, "views": report})


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def insert_drawing_object(
    type_name: Annotated[str, Field(description="Drawing API type to create, e.g. 'Text', 'LevelMark', 'Symbol', 'Cloud' (see `describe_drawing_api`)")],
    args: Annotated[
        list[Any],
        Field(
            description="Constructor arguments in order. Use the view key string prefixed with '#', e.g. '#SectionView_13102', for a view; '@handle' for objects; {x, y} for points; '$drawing' / '$sheet'"
        ),
    ],
    values: Annotated[dict[str, Any], Field(description="Member paths to set after insert, as in `set_drawing_object_attributes`")] = {},
    dry_run: Annotated[bool, Field(description="Only report which constructor would be used")] = False,
) -> ToolResult:
    """
    Create and insert any insertable drawing object, choosing the constructor that fits `args`.

    When no constructor fits, the error lists every constructor of the type.

    ## EXAMPLES
    # A level mark in a section view
    {"type_name": "LevelMark", "args": ["#SectionView_13102", {"x": 0, "y": 1200}, {"x": 0, "y": 0}]}
    """
    session = DrawingSession()
    resolved_args = _resolve_view_args(session, args)
    t = find_type(type_name)
    if dry_run:
        ctor, _ = resolve_constructor(t, resolved_args, session.ctx)
        return ToolResult(structured_content={"status": "success", "dry_run": True, "constructor": method_signature(ctor)})
    created = construct(t, resolved_args, session.ctx)
    obj = created.value
    if not obj.Insert():
        raise RuntimeError(f"Insert() failed for the new {type_name} (constructor {created.signature}).")
    applied, errors = apply_paths(obj, values, session.ctx) if values else ({}, {})
    if applied:
        obj.Modify()
    session.commit(f"inserting a {type_name}")
    result = describe_object(obj)
    result.update(object_geometry(obj))
    return ToolResult(
        structured_content={"status": "success" if not errors else "partial", "constructor": created.signature, "object": result, "applied": applied, "errors": errors, "notes": created.notes}
    )


def _resolve_view_args(session: DrawingSession, args: list[Any]) -> list[Any]:
    """Replace '#<view_key>' strings with the live view object."""
    out: list[Any] = []
    for a in args:
        if isinstance(a, str) and a.startswith("#"):
            out.append(session.view(a[1:]).view)
        else:
            out.append(a)
    return out


@drawing_objects_provider.tool(tags={"drawings", "drawing_objects"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def describe_drawing_api(
    query: Annotated[str, Field(description="A type name ('LevelMark', 'Text.TextAttributes') to describe, or a wildcard pattern ('*Dimension*Attributes') to search")],
    member_pattern: Annotated[str | None, Field(description="When describing one type, only members whose name matches")] = None,
    limit: Annotated[int, Field(description="Max search results", ge=1)] = 100,
) -> ToolResult:
    """
    Browse the installed Tekla.Structures.Drawing API: types, constructors, methods, properties, enum values.

    Read from the loaded DLL, so it matches this Tekla version exactly. A plain name that matches one
    type returns its full description; anything else returns a list of matching types.
    """
    has_wildcard = any(c in query for c in "*?[")
    if not has_wildcard:
        try:
            return ToolResult(structured_content={"status": "success", "type": describe_type(find_type(query), member_pattern)})
        except ValueError:
            pass
    hits = search_types(query, limit)
    return ToolResult(structured_content={"status": "success" if hits else "warning", "matches": hits, "count": len(hits), "message": None if hits else f"No drawing API type matches '{query}'."})
