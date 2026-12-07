"""
Annotation tools: text, marks, dimensions, level marks, symbols, graphics, links, embedded files.

Points are in the view's own coordinate system (model mm in the view plane; paper mm
on the sheet) - the same system `get_drawing_objects` reports. Constructors are picked
at run time by the reflection core, so a 2025 signature that differs from the docs
still resolves, and a mismatch reports the real constructors.
"""

from typing import Annotated, Any, Literal

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import BaseModel, Field

from tekla_mcp_server.init import logger
from tekla_mcp_server.providers.drawing_objects_provider import set_drawing_object_attributes
from tekla_mcp_server.providers.drawings_provider import _find_unmarked_in_view
from tekla_mcp_server.tekla.drawing_api import (
    construct,
    find_type,
    invoke_method,
    invoke_static,
    object_geometry,
    to_json,
)
from tekla_mcp_server.tekla.drawing_session import DrawingSession, apply_paths, describe_object
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.utils import mcp_handler

annotations_provider = LocalProvider()

OPERATION_TYPE = "Tekla.Structures.Drawing.Operations.Operation"

PointJson = dict[str, float] | list[float]


class _Insert(BaseModel):
    """Common fields of one object to insert."""

    view_key: str = Field(description="View to insert into (from `get_drawing_views`); the sheet's key puts it on the sheet")
    values: dict[str, Any] = Field(default_factory=dict, description="Member paths to set after insert, as in `set_drawing_object_attributes`")


class TextInput(_Insert):
    text: str = Field(description="Note text; '\\n' for a new line")
    point: PointJson = Field(description="Insertion point {x, y}")
    leader_to: PointJson | None = Field(None, description="Point the leader line points at; no leader when omitted")
    attributes_file: str | None = Field(None, description="Saved text properties file, e.g. 'standard'")


class LevelMarkInput(_Insert):
    point: PointJson = Field(description="Where the mark sits")
    base_point: PointJson = Field(description="The level the mark measures (the arrow tip)")


class SymbolInput(_Insert):
    point: PointJson = Field(description="Insertion point")
    symbol_file: str = Field(description="Symbol library file without extension, e.g. 'xsteel'")
    symbol_index: int = Field(ge=0, description="Symbol number in the library")


class GraphicInput(_Insert):
    kind: Literal["line", "polyline", "polygon", "rectangle", "circle", "cloud", "arc"] = Field(description="Shape")
    points: list[PointJson] = Field(min_length=1, description="line/rectangle: 2 points (corners); circle: 1 (centre); arc: 2 + radius or 3; polyline/polygon/cloud: 2+")
    radius: float | None = Field(None, gt=0, description="circle and two-point arc")


class LinkInput(_Insert):
    kind: Literal["hyperlink", "drawing_link"] = Field(description="Hyperlink opens a URL; drawing link opens a drawing")
    points: list[PointJson] = Field(min_length=1, max_length=2, description="Corner point(s) of the link frame")
    target: str = Field(description="URL, or the target drawing's name")


class FileInput(_Insert):
    kind: Literal["dwg", "image", "text_file"] = Field(description="DWG/DXF, image, or text file")
    points: list[PointJson] = Field(min_length=1, max_length=2, description="Insertion point, plus an optional second corner for size")
    file: str = Field(description="Full path of the file on the Tekla computer")


def _insert_all(session: DrawingSession, items: list[tuple[str, list[Any], dict[str, Any], str]]) -> tuple[list[dict[str, Any]], int]:
    """
    Construct, insert and configure objects; one commit at the end.

    Args:
        session: Drawing session.
        items: (type name, constructor args, member paths, view_key) per object.

    Returns:
        (per-item results, number inserted)
    """
    results: list[dict[str, Any]] = []
    inserted = 0
    for type_name, args, values, view_key in items:
        try:
            created = construct(find_type(type_name), args, session.ctx)
            obj = created.value
            if not obj.Insert():
                results.append({"type": type_name, "view_key": view_key, "status": "error", "message": f"Insert() failed (constructor {created.signature})"})
                continue
            inserted += 1
            entry = describe_object(obj, view_key)
            entry["status"] = "success"
            if values:
                applied, errors = apply_paths(obj, values, session.ctx)
                if applied:
                    obj.Modify()
                entry["applied"] = applied
                if errors:
                    entry["status"] = "partial"
                    entry["errors"] = errors
            entry.update(object_geometry(obj))
            results.append(entry)
        except Exception as e:
            logger.warning("insert %s failed: %s", type_name, e)
            results.append({"type": type_name, "view_key": view_key, "status": "error", "message": str(e)})
    if inserted:
        session.commit(f"inserting {inserted} object(s)")
    return results, inserted


def _status(results: list[dict[str, Any]]) -> str:
    ok = sum(1 for r in results if r.get("status") == "success")
    if ok == len(results):
        return "success"
    return "partial" if ok or any(r.get("status") == "partial" for r in results) else "error"


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_text(texts: Annotated[list[TextInput], Field(description="Notes to place", min_length=1)]) -> ToolResult:
    """
    Place text notes in drawing views or on the sheet, with or without a leader line.

    ## EXAMPLES
    {"texts": [{"view_key": "SectionView_13102", "text": "GROUT 30 MIN", "point": {"x": 400, "y": -300}, "leader_to": {"x": 150, "y": -40}}]}
    """
    session = DrawingSession()
    items = []
    for t in texts:
        view = session.view(t.view_key).view
        args: list[Any] = [view, t.point, t.text]
        if t.leader_to is not None:
            args.append(construct(find_type("LeaderLinePlacing"), [t.leader_to], session.ctx).value)
        if t.attributes_file:
            args.append(construct(find_type("Text.TextAttributes"), [t.attributes_file], session.ctx).value)
        items.append(("Text", args, t.values, t.view_key))
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def edit_texts(
    handles: Annotated[list[str], Field(description="Text handles (from `get_drawing_objects`)", min_length=1)],
    text: Annotated[str | None, Field(description="New wording")] = None,
    font_height: Annotated[float | None, Field(description="Text height, paper mm", gt=0)] = None,
    color: Annotated[str | None, Field(description="DrawingColors name, e.g. 'Black', 'Red', 'Green'")] = None,
    frame: Annotated[str | None, Field(description="FrameTypes name, e.g. 'None', 'Rectangular', 'Round'")] = None,
    values: Annotated[dict[str, Any], Field(description="Any other member paths, as in `set_drawing_object_attributes`")] = {},
) -> ToolResult:
    """
    Change the wording or look of text notes.
    """
    paths: dict[str, Any] = dict(values)
    if text is not None:
        paths["TextString"] = text
    if font_height is not None:
        paths["Attributes.Font.Height"] = font_height
    if color is not None:
        paths["Attributes.Font.Color"] = color
    if frame is not None:
        paths["Attributes.Frame.Type"] = frame
    if not paths:
        raise ValueError("Nothing to change: pass text, font_height, color, frame or values.")
    return set_drawing_object_attributes(handles=handles, values=paths)


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_marks(
    view_key: Annotated[str, Field(description="View to mark in (from `get_drawing_views`)")],
    guids: Annotated[list[str], Field(description="Model GUIDs of parts or bolt groups to mark")] = [],
    unmarked: Annotated[list[Literal["parts", "bolts"]], Field(description="Also mark every unmarked object of these kinds in the view")] = [],
    attributes_file: Annotated[str | None, Field(description="Saved mark properties file; Tekla's current setting when omitted")] = None,
) -> ToolResult:
    """
    Add part marks or bolt marks in a view - for given model objects, or for everything unmarked.

    Use `check_for_unmarked_objects` to see what is missing first.
    """
    if not guids and not unmarked:
        raise ValueError("Pass guids, unmarked, or both.")
    session = DrawingSession()
    view = session.view(view_key)
    model = TeklaModel()
    targets = list(dict.fromkeys(guids))
    if unmarked:
        _, missing_marks, _ = _find_unmarked_in_view(view, model, set(unmarked))
        targets.extend(u["guid"] for u in missing_marks if u.get("guid") and u["guid"] not in targets)

    items = []
    not_in_view: list[str] = []
    for guid in targets:
        model_obj = model.get_object_by_guid(guid)
        if model_obj is None:
            not_in_view.append(guid)
            continue
        enum = view.view.GetModelObjects(model_obj.Identifier)
        drawing_obj = None
        while enum.MoveNext():
            drawing_obj = enum.Current
            break
        if drawing_obj is None:
            not_in_view.append(guid)
            continue
        args: list[Any] = [drawing_obj]
        values: dict[str, Any] = {}
        if attributes_file:
            values["Attributes"] = attributes_file
        items.append(("Mark", args, values, view_key))
    results, inserted = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results) if results else "warning", "inserted": inserted, "results": results, "not_in_view": not_in_view})


def _run_operation(session: DrawingSession, method: str, handles: list[str]) -> ToolResult:
    found, missing = session.handles.resolve(handles)
    if missing:
        raise ValueError(f"Handles not in the open drawing: {missing}")
    result = invoke_static(find_type(OPERATION_TYPE), method, [[f"@{h}" for h in found]], session.ctx)
    session.commit(method)
    return ToolResult(structured_content={"status": "success" if result.value is not False else "error", "signature": result.signature, "result": to_json(result.value)})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def merge_marks(handles: Annotated[list[str], Field(description="Mark handles with the same type and similar content", min_length=2)]) -> ToolResult:
    """
    Merge marks into one mark set (Tekla's Merge marks). Associative notes, mark sets and template content are not supported by Tekla.
    """
    return _run_operation(DrawingSession(), "MergeMarks", handles)


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def split_marks(handles: Annotated[list[str], Field(description="Mark set handles to split back into their marks", min_length=1)]) -> ToolResult:
    """
    Split merged mark sets back into their original marks.
    """
    return _run_operation(DrawingSession(), "SplitMarks", handles)


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def set_presentation_order(
    handles: Annotated[list[str], Field(description="Objects in drawing order: the last one is drawn on top", min_length=2)],
) -> ToolResult:
    """
    Set which overlapping objects are drawn on top (e.g. a text background over a hatch).
    """
    return _run_operation(DrawingSession(), "SortObjectsByPresentationOrder", handles)


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_straight_dimensions(
    view_key: Annotated[str, Field(description="View to dimension (from `get_drawing_views`)")],
    points: Annotated[list[PointJson], Field(description="Points to dimension between, in order (view coordinates)", min_length=2)],
    direction: Annotated[PointJson, Field(description="Which side the dimension line goes, as a vector: {x: 0, y: 1} = above, {x: 1, y: 0} = right")] = {"x": 0, "y": 1},
    distance: Annotated[float, Field(description="Offset of the dimension line from the points, passed to Tekla as is (view units)")] = 200.0,
    attributes_file: Annotated[str | None, Field(description="Saved dimension properties file, e.g. 'standard'")] = None,
) -> ToolResult:
    """
    Create a straight dimension chain through the given points.
    """
    session = DrawingSession()
    view = session.view(view_key).view
    handler = construct(find_type("StraightDimensionSetHandler"), [], session.ctx).value
    args: list[Any] = [view, points, direction, distance]
    if attributes_file:
        args.append(attributes_file)
    result = invoke_method(handler, "CreateDimensionSet", args, session.ctx)
    dim = result.value
    if dim is None:
        raise RuntimeError(f"CreateDimensionSet returned nothing ({result.signature}).")
    session.commit("creating a dimension set")
    info = describe_object(dim, view_key)
    info.update(object_geometry(dim))
    return ToolResult(structured_content={"status": "success", "signature": result.signature, "dimension": info})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def edit_dimensions(
    handles: Annotated[list[str], Field(description="Dimension set handles", min_length=1)],
    attributes_file: Annotated[str | None, Field(description="Load a saved dimension properties file into them")] = None,
    values: Annotated[dict[str, Any], Field(description="Member paths, e.g. {'Attributes.Format.Precision': 'OnePerOne'} (see `get_drawing_object_attributes`)")] = {},
) -> ToolResult:
    """
    Restyle dimension sets: load saved properties and/or set precision, units, exaggeration, placing.
    """
    paths: dict[str, Any] = {}
    if attributes_file:
        paths["Attributes"] = attributes_file
    paths.update(values)
    if not paths:
        raise ValueError("Pass attributes_file or values.")
    return set_drawing_object_attributes(handles=handles, values=paths)


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_level_marks(marks: Annotated[list[LevelMarkInput], Field(description="Level marks to place", min_length=1)]) -> ToolResult:
    """
    Place level marks: the mark at `point`, measuring the level at `base_point`.
    """
    session = DrawingSession()
    items = [("LevelMark", [session.view(m.view_key).view, m.point, m.base_point], m.values, m.view_key) for m in marks]
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_symbols(symbols: Annotated[list[SymbolInput], Field(description="Symbols to place", min_length=1)]) -> ToolResult:
    """
    Place symbols from a symbol library (.sym), e.g. weld, north or section symbols.
    """
    session = DrawingSession()
    items = []
    for s in symbols:
        info = construct(find_type("SymbolInfo"), [s.symbol_file, s.symbol_index], session.ctx).value
        items.append(("Symbol", [session.view(s.view_key).view, s.point, info], s.values, s.view_key))
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})


_GRAPHIC_TYPES = {"line": "Line", "polyline": "Polyline", "polygon": "Polygon", "rectangle": "Rectangle", "circle": "Circle", "cloud": "Cloud", "arc": "Arc"}


def _graphic_args(view: Any, g: GraphicInput) -> list[Any]:
    n = len(g.points)
    if g.kind in ("line", "rectangle"):
        if n != 2:
            raise ValueError(f"{g.kind} needs 2 points")
        return [view, g.points[0], g.points[1]]
    if g.kind == "circle":
        if n != 1 or g.radius is None:
            raise ValueError("circle needs 1 point and a radius")
        return [view, g.points[0], g.radius]
    if g.kind == "arc":
        if n == 2 and g.radius is not None:
            return [view, g.points[0], g.points[1], g.radius]
        if n == 3:
            return [view, g.points[0], g.points[1], g.points[2]]
        raise ValueError("arc needs 2 points and a radius, or 3 points")
    if n < 2:
        raise ValueError(f"{g.kind} needs at least 2 points")
    return [view, list(g.points)]


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_graphics(shapes: Annotated[list[GraphicInput], Field(description="Shapes to draw", min_length=1)]) -> ToolResult:
    """
    Draw lines, polylines, polygons, rectangles, circles, arcs and clouds.

    Set colour, line type or hatch through `values`, e.g. {'Attributes.Line.Color': 'Red'}.
    """
    session = DrawingSession()
    items = []
    for g in shapes:
        items.append((_GRAPHIC_TYPES[g.kind], _graphic_args(session.view(g.view_key).view, g), g.values, g.view_key))
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_links(links: Annotated[list[LinkInput], Field(description="Links to place", min_length=1)]) -> ToolResult:
    """
    Place hyperlinks (open a URL) or drawing links (open another drawing) on a drawing.
    """
    session = DrawingSession()
    items = []
    for link in links:
        type_name = "HyperLink" if link.kind == "hyperlink" else "DrawingLink"
        items.append((type_name, [session.view(link.view_key).view, *link.points, link.target], link.values, link.view_key))
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})


@annotations_provider.tool(tags={"drawings", "drawing_annotations"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def insert_dwg_or_image(files: Annotated[list[FileInput], Field(description="Files to insert", min_length=1)]) -> ToolResult:
    """
    Insert a DWG/DXF, an image or a text file into a drawing (e.g. a standard detail or a logo).
    """
    session = DrawingSession()
    type_names = {"dwg": "DwgObject", "image": "Image", "text_file": "TextFile"}
    items = [(type_names[f.kind], [session.view(f.view_key).view, *f.points, f.file], f.values, f.view_key) for f in files]
    results, _ = _insert_all(session, items)
    return ToolResult(structured_content={"status": _status(results), "results": results})
