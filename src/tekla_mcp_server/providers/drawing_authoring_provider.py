"""
Drawing authoring tools: create views and drawings, shape views, layout, status, plug-ins.

View creation uses Tekla's static View.Create*View methods and Drawing.Automation's
DrawingCreator; overloads are chosen at run time by the reflection core, and a
mismatch lists the real signatures of the installed version.
"""

from typing import Annotated, Any, Literal

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import Field

from tekla_mcp_server.init import logger
from tekla_mcp_server.tekla.drawing_api import (
    ConversionContext,
    InvokeResult,
    NoMatchingOverloadError,
    construct,
    describe_type,
    find_type,
    invoke_method,
    invoke_static,
    method_signature,
    object_handle,
    resolve_static,
    to_json,
)
from tekla_mcp_server.tekla.drawing_session import DrawingSession, apply_paths
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.utils import mcp_handler

drawing_authoring_provider = LocalProvider()

PointJson = dict[str, float] | list[float]


def _created_views(session: DrawingSession, result: InvokeResult) -> dict[str, Any]:
    """Describe the views and marks a View.Create*View call returned through out-parameters."""
    session._views = None  # new views: rebuild the key index
    out: dict[str, Any] = {}
    for name, value in result.out_values.items():
        if value is None:
            continue
        key = session.key_of_view(value) if hasattr(value, "Attributes") and hasattr(value, "IsSheet") else None
        out[name] = {"view_key": key} if key else {"handle": object_handle(value), "type": str(value.GetType().Name)}
    return out


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_section_view(
    view_key: Annotated[str, Field(description="View to cut (from `get_drawing_views`)")],
    start_point: Annotated[PointJson, Field(description="Section line start (view coordinates)")],
    end_point: Annotated[PointJson, Field(description="Section line end (view coordinates)")],
    insertion_point: Annotated[PointJson, Field(description="Where the new view goes on the sheet (paper mm)")],
    depth_up: Annotated[float, Field(description="View depth towards the viewer, model mm", ge=0)] = 100.0,
    depth_down: Annotated[float, Field(description="View depth away from the viewer, model mm", ge=0)] = 100.0,
    view_attributes: Annotated[str, Field(description="Saved view properties file")] = "standard",
    mark_attributes: Annotated[str, Field(description="Saved section mark properties file")] = "standard",
) -> ToolResult:
    """
    Create a section view and its section mark from a line drawn across an existing view.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    result = invoke_static(
        find_type("View"),
        "CreateSectionView",
        [view, start_point, end_point, insertion_point, depth_up, depth_down, view_attributes, mark_attributes],
        session.ctx,
    )
    if result.value is False:
        raise RuntimeError("CreateSectionView returned false.")
    session.commit("creating a section view")
    return ToolResult(structured_content={"status": "success", "signature": result.signature, "created": _created_views(session, result)})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_detail_view(
    view_key: Annotated[str, Field(description="View to take the detail from")],
    center_point: Annotated[PointJson, Field(description="Detail centre (view coordinates)")],
    boundary_point: Annotated[PointJson, Field(description="A point on the detail boundary (sets its radius)")],
    label_point: Annotated[PointJson, Field(description="Where the detail mark label goes")],
    insertion_point: Annotated[PointJson, Field(description="Where the new view goes on the sheet (paper mm)")],
    view_attributes: Annotated[str, Field(description="Saved view properties file")] = "standard",
    mark_attributes: Annotated[str, Field(description="Saved detail mark properties file")] = "standard",
) -> ToolResult:
    """
    Create a detail view and its detail mark.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    result = invoke_static(
        find_type("View"),
        "CreateDetailView",
        [view, center_point, boundary_point, label_point, insertion_point, view_attributes, mark_attributes],
        session.ctx,
    )
    if result.value is False:
        raise RuntimeError("CreateDetailView returned false.")
    session.commit("creating a detail view")
    return ToolResult(structured_content={"status": "success", "signature": result.signature, "created": _created_views(session, result)})


_BASE_VIEW_METHODS = {"front": "CreateFrontView", "top": "CreateTopView", "back": "CreateBackView", "bottom": "CreateBottomView", "3d": "Create3dView"}


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_base_view(
    kind: Annotated[Literal["front", "top", "back", "bottom", "3d"], Field(description="Which projection")],
    args: Annotated[
        list[Any],
        Field(
            description="Arguments of View.Create<Kind>View in order, without out-parameters. '$drawing' = the open drawing, {x, y} = a point, a string for an attributes class loads that file. Run with dry_run to list the overloads"
        ),
    ] = [],
    dry_run: Annotated[bool, Field(description="Only list the available overloads and which one `args` picks")] = False,
) -> ToolResult:
    """
    Create a front, top, back, bottom or 3D view on the open drawing's sheet.

    The overloads differ between Tekla versions, so run once with `dry_run` to see them.
    """
    session = DrawingSession()
    view_type = find_type("View")
    method = _BASE_VIEW_METHODS[kind]
    if dry_run:
        overloads = describe_type(view_type, member_pattern=method)["methods"]
        picked = None
        if args:
            try:
                picked = method_signature(resolve_static(view_type, method, args, session.ctx)[0])
            except NoMatchingOverloadError:
                picked = None
        return ToolResult(structured_content={"status": "success", "dry_run": True, "overloads": overloads, "picked": picked})
    result = invoke_static(view_type, method, args, session.ctx)
    if result.value is False:
        raise RuntimeError(f"{method} returned false.")
    session.commit(f"creating a {kind} view")
    return ToolResult(structured_content={"status": "success", "signature": result.signature, "created": _created_views(session, result), "result": to_json(result.value)})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_view_extents(
    view_key: Annotated[str, Field(description="View to crop")],
    restriction_box: Annotated[
        dict[str, PointJson],
        Field(description="View volume as {'min': {x,y,z}, 'max': {x,y,z}} in view coordinates; read the current one with `get_drawing_object_attributes` (path 'RestrictionBox')"),
    ],
) -> ToolResult:
    """
    Crop a view to a model volume (its restriction box): limits depth and visible area.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    applied, errors = apply_paths(view, {"RestrictionBox": restriction_box}, session.ctx)
    if errors:
        raise RuntimeError(errors["RestrictionBox"])
    if not view.Modify():
        raise RuntimeError("Modify() failed for the view.")
    session.commit("setting view extents")
    return ToolResult(structured_content={"status": "success", "restriction_box": applied.get("RestrictionBox")})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def rotate_view(
    view_key: Annotated[str, Field(description="View to rotate")],
    angle: Annotated[float, Field(description="Angle in degrees")],
    axis: Annotated[
        Literal["drawing_plane", "x", "y", "z"], Field(description="'drawing_plane' rotates on the sheet (like the Rotate view command); x/y/z rotate the model in the view")
    ] = "drawing_plane",
) -> ToolResult:
    """
    Rotate a view on the sheet or about a model axis.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    method = {"drawing_plane": "RotateViewOnDrawingPlane", "x": "RotateViewOnAxisX", "y": "RotateViewOnAxisY", "z": "RotateViewOnAxisZ"}[axis]
    result = invoke_method(view, method, [angle], session.ctx)
    if result.value is False:
        raise RuntimeError(f"{method} returned false.")
    view.Modify()
    session.commit("rotating a view")
    return ToolResult(structured_content={"status": "success", "signature": result.signature})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_view_shortening(
    view_key: Annotated[str, Field(description="View to shorten")],
    values: Annotated[
        dict[str, Any],
        Field(description="Members of the view's Attributes.Shortening, e.g. {'CutParts': true, 'MinimumLength': 500}; see `get_drawing_object_attributes` with path 'Attributes.Shortening'"),
    ],
) -> ToolResult:
    """
    Turn on or tune view shortening for long parts.
    """
    if not values:
        raise ValueError("values is required")
    session = DrawingSession()
    view = session.view(view_key).view
    applied, errors = apply_paths(view, {f"Attributes.Shortening.{k}": v for k, v in values.items()}, session.ctx)
    if applied and not view.Modify():
        raise RuntimeError("Modify() failed for the view.")
    if applied:
        session.commit("changing view shortening")
    return ToolResult(structured_content={"status": "success" if not errors else "partial" if applied else "error", "applied": applied, "errors": errors})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def place_views() -> ToolResult:
    """
    Let Tekla re-arrange the open drawing's views and resize the sheet so nothing overlaps.

    Overrides manual view positions - use `move_view` for single views instead.
    """
    session = DrawingSession()
    if not session.drawing.drawing.PlaceViews():
        raise RuntimeError("PlaceViews() returned false.")
    session.commit("placing views")
    return ToolResult(structured_content={"status": "success"})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_drawing_layout(
    values: Annotated[
        dict[str, Any], Field(description="Members of the open drawing's Layout, e.g. {'SheetSize.Width': 841, 'SheetSize.Height': 594}. `describe_drawing_api` with 'LayoutAttributes' lists them")
    ],
) -> ToolResult:
    """
    Change the open drawing's layout: sheet size, size mode, table layout.
    """
    if not values:
        raise ValueError("values is required")
    session = DrawingSession()
    drawing = session.drawing.drawing
    applied, errors = apply_paths(drawing, {f"Layout.{k}": v for k, v in values.items()}, session.ctx)
    if applied and not drawing.Modify():
        raise RuntimeError("Modify() failed for the drawing.")
    if applied:
        session.commit("changing the layout")
    return ToolResult(structured_content={"status": "success" if not errors else "partial" if applied else "error", "applied": applied, "errors": errors})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_drawings_status(
    marks: Annotated[list[str], Field(description="Drawing marks. Selected drawings in Document manager when empty")] = [],
    locked: Annotated[bool | None, Field(description="Lock or unlock")] = None,
    frozen: Annotated[bool | None, Field(description="Freeze or unfreeze")] = None,
    ready_for_issue: Annotated[bool | None, Field(description="Mark or unmark ready for issue")] = None,
    commit_message: Annotated[str | None, Field(description="Commit message saved with the open drawing's changes (open drawing only)")] = None,
) -> ToolResult:
    """
    Lock, freeze or mark drawings ready for issue, and/or save a commit message on the open drawing.

    Use `set_drawings_issue_state` to issue or unissue.
    """
    flags = {k: v for k, v in (("IsLocked", locked), ("IsFrozen", frozen), ("IsReadyForIssue", ready_for_issue)) if v is not None}
    if not flags and commit_message is None:
        raise ValueError("Pass locked, frozen, ready_for_issue or commit_message.")
    handler = TeklaDrawingHandler()
    results: list[dict[str, Any]] = []
    ctx = ConversionContext()
    if flags:
        for drawing in handler.get_drawings_by_marks(marks or None):
            applied, errors = apply_paths(drawing.drawing, flags, ctx)
            ok = bool(applied) and bool(drawing.drawing.Modify())
            results.append({"mark": drawing.mark, "status": "success" if ok and not errors else "partial" if ok else "error", "applied": applied, "errors": errors})
    if commit_message is not None:
        active = handler.require_active_drawing()
        ok = bool(active.drawing.CommitChanges(commit_message))
        results.append({"mark": active.mark, "status": "success" if ok else "error", "commit_message": commit_message})
    good = sum(1 for r in results if r["status"] == "success")
    status = "success" if good == len(results) else "partial" if good else "error"
    return ToolResult(structured_content={"status": status, "results": results})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_drawings(
    rule_file: Annotated[str, Field(description="AutoDrawing rule file name, as in Tekla's AutoDrawings dialog")],
    guids: Annotated[list[str], Field(description="Model GUIDs of the parts or assemblies to draw", min_length=1)],
) -> ToolResult:
    """
    Create drawings with an AutoDrawing rule (Drawing.Automation.DrawingCreator).

    Close the drawing editor first: Tekla refuses while a drawing is open. Run numbering before.
    """
    creator = find_type("Tekla.Structures.Drawing.Automation.DrawingCreator")
    model = TeklaModel()
    ctx = ConversionContext(identifier_for_guid=lambda g: o.Identifier if (o := model.get_object_by_guid(g)) is not None else None)
    try:
        result = invoke_static(creator, "CreateDrawings", [rule_file, guids], ctx)
        results = [{"guids": guids, "signature": result.signature, "result": to_json(result.value), "out": {k: to_json(v) for k, v in result.out_values.items()}}]
    except NoMatchingOverloadError:
        # Some versions take one Identifier per call
        results = []
        for g in guids:
            r = invoke_static(creator, "CreateDrawings", [rule_file, g], ctx)
            results.append({"guid": g, "signature": r.signature, "result": to_json(r.value), "out": {k: to_json(v) for k, v in r.out_values.items()}})
    return ToolResult(structured_content={"status": "success", "results": results, "message": "Check Document manager for the new drawings."})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_ga_drawing(
    name: Annotated[str, Field(description="Drawing name")],
    attributes_file: Annotated[str, Field(description="Saved GA drawing properties file")] = "standard",
    open_after: Annotated[bool, Field(description="Open it in the drawing editor")] = False,
) -> ToolResult:
    """
    Create an empty GA drawing; add views with `create_base_view` or `insert_drawing_object`.
    """
    ga_type = find_type("GADrawing")
    ctx = ConversionContext()
    try:
        created = construct(ga_type, [name, attributes_file], ctx)
    except NoMatchingOverloadError:
        created = construct(ga_type, [attributes_file], ctx)
        created.value.Name = name
    drawing = created.value
    if not drawing.Insert():
        raise RuntimeError(f"Insert() failed for the new GA drawing ({created.signature}).")
    mark = str(drawing.Mark)
    if open_after:
        handler = TeklaDrawingHandler()
        if not handler.handler.SetActiveDrawing(drawing):
            logger.warning("create_ga_drawing: SetActiveDrawing failed for %s", mark)
    return ToolResult(structured_content={"status": "success", "mark": mark, "name": name, "constructor": created.signature})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def delete_drawings(
    marks: Annotated[list[str], Field(description="Drawing marks to delete", min_length=1)],
    confirm: Annotated[bool, Field(description="Must be true: deleting a drawing cannot be undone from here")] = False,
) -> ToolResult:
    """
    Delete drawings from the model. The open drawing cannot be deleted.

    Without `confirm: true` the tool only lists what it would delete.
    """
    handler = TeklaDrawingHandler()
    drawings, missing = handler.find_drawings_by_marks(marks)
    if missing:
        # Same rule as the other `marks` tools: all or none
        raise ValueError(f"No drawing with mark(s) {missing}. Nothing was deleted.")
    active = handler.get_active_drawing()
    active_mark = active.mark if active is not None else None
    targets = [d for d in drawings if d.mark != active_mark]
    skipped = [d.mark for d in drawings if d.mark == active_mark]
    if not confirm:
        return ToolResult(structured_content={"status": "success", "dry_run": True, "would_delete": [d.mark for d in targets], "skipped_open_drawing": skipped})
    deleted: list[str] = []
    failed: list[str] = []
    for d in targets:
        try:
            (deleted if d.drawing.Delete() else failed).append(d.mark)
        except Exception as e:
            logger.warning("Delete() failed for drawing %s: %s", d.mark, e)
            failed.append(d.mark)
    status = "success" if not failed and not skipped else "partial" if deleted else "error"
    return ToolResult(structured_content={"status": status, "deleted": deleted, "failed": failed, "skipped_open_drawing": skipped})


@drawing_authoring_provider.tool(tags={"drawings", "drawing_authoring"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def insert_drawing_plugin(
    view_key: Annotated[str, Field(description="View to run the plug-in in")],
    plugin_name: Annotated[str, Field(description="Plug-in name as Tekla knows it")],
    attributes: Annotated[dict[str, Any], Field(description="Plug-in attributes to set (SetAttribute name -> value)")] = {},
    points: Annotated[list[PointJson], Field(description="Points the plug-in would ask you to pick, in order (view coordinates)")] = [],
) -> ToolResult:
    """
    Run a drawing plug-in (e.g. an automatic dimensioning tool) without picking by hand.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    plugin = construct(find_type("Plugin"), [view, plugin_name], session.ctx).value
    for key, value in attributes.items():
        invoke_method(plugin, "SetAttribute", [key, value], session.ctx)
    if points:
        picker = construct(find_type("PluginPickerInput"), [], session.ctx).value
        for p in points:
            pick = construct(find_type("PickerInputPoint"), [view, p], session.ctx).value
            invoke_method(picker, "Add", [pick], session.ctx)
        result = invoke_method(plugin, "Insert", [picker], session.ctx)
        ok = result.value is not False
    else:
        ok = bool(plugin.Insert())
    if not ok:
        raise RuntimeError(f"Plug-in '{plugin_name}' Insert() returned false.")
    session.commit(f"inserting plug-in {plugin_name}")
    return ToolResult(structured_content={"status": "success", "handle": object_handle(plugin)})
