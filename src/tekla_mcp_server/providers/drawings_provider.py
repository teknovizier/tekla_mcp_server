"""
Drawing tools provider for Tekla MCP server.

Uses LocalProvider for modular organization and callable decorator pattern.
"""

import math
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Annotated, Literal, TypeVar

import ezdxf

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import Field

from tekla_mcp_server.config import (
    get_advanced_option_directories,
    get_config_dir,
    get_default_export_settings,
    get_default_print_settings,
    get_export_timeout,
    get_export_output_dir,
    get_max_new_drawings,
    get_mcp_data_dir,
    get_tolerance,
)
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import (
    DWG_FILE_VERSION_MAP,
    FORMAT_TO_FILE_EXTENSION,
    DrawingExportFormat,
    DrawingExportVersion,
    DrawingType,
    FilterCondition,
    FilterGroup,
    MarkGroup,
    StringFilterOption,
    ViewAttributes,
)
from tekla_mcp_server.utils import flag_empty_scope, mcp_handler, normalize_guid, resolve_model_relative_dir
from tekla_mcp_server.drawing_export import (
    DWGSETTING_EXTENSION,
    PDF_PRINT_OPTIONS_EXTENSION,
    install_export_settings_content,
    patch_dwgsetting_xml,
    patch_pdf_print_options_xml,
    pdf_print_options_outputs_single_file,
)
from tekla_mcp_server.tekla.filter_builder import FILTER_ADAPTER, build_filter_expression, prepare_filter_tree, to_filter_option
from tekla_mcp_server.tekla.utils import (
    WorkPlaneScope,
    ensure_macro_installed,
    ensure_export_settings_installed,
    get_available_attribute_files,
    get_oriented_box,
    get_solid_vertices,
    refresh_attribute_files,
    require_attribute_file,
    require_selection_filter,
    wait_for_macro,
)
from tekla_mcp_server.providers.operations_provider import run_macro
from tekla_mcp_server.tekla.drawing_utils import (
    matches_string_filter,
    map_sheet_size_to_paper_size,
    detect_sheet_grid,
    assign_sheet_number,
    draw_cloud_bbox,
    is_check_cloud,
    color_for_issue_types,
    detect_section_parents,
    find_section_mark_owners,
    compute_section_alignment,
    categorize_drawing_object,
    extract_annotation_content,
    CATEGORY_TYPES,
    DEFAULT_ANNOTATION_CATEGORIES,
)
from tekla_mcp_server.dxf_operations import (
    run_collision_checks,
    resolve_entities,
    align_entities_to_sheet,
    collect_attach_targets,
    shortened_axis_to_sheet,
    shortening_gaps_from_boxes,
    dimension_point_is_attached,
    AttachTargets,
    MARK_CLOUD_MARGIN,
)
from tekla_mcp_server.geometry import (
    BBox,
    SectionCut,
    SectionDirection,
    beside_offset,
    find_box_overlaps,
    join_section_group,
    push_clear,
    resolve_section_direction,
    section_cut_at,
    section_cut_points,
    sticks_out,
)
from tekla_mcp_server.tekla.wrappers.drawing import TeklaDrawing
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.wrappers.model_object import wrap_model_object, TeklaAssembly, TeklaBeam, TeklaBoltGroup, TeklaPart
from tekla_mcp_server.tekla.wrappers.view import TeklaDrawingView
from tekla_mcp_server.tekla.loader import (
    Assembly,
    AssemblyDrawing,
    BaseRebarGroup,
    BoltGroup,
    CastUnitDrawing,
    Cloud,
    RectangularCloud,
    CurvedSectionMark,
    DetailMark,
    DrawingColors,
    DrawingConnection,
    DrawingModelObject,
    LevelMark,
    Mark,
    ModelObject,
    Operation,
    Part,
    Point,
    RebarMesh,
    RebarStrand,
    SinglePartDrawing,
    SectionMark,
    SingleRebar,
    StraightDimension,
    StraightDimensionSet,
)


drawings_provider = LocalProvider()

_T = TypeVar("_T")

# Internal collision-check setting (config/attributes): remaps drawing objects onto
# custom TEKLA_MCP_* layers the DXF parser depends on, with a TEKLA_MCP_ file prefix.
# Used as-is by check_drawing_collisions, always DXF.
COLLISION_EXPORT_SETTING = "TEKLA_MCP_COLLISION_LAYERS"

# Clean base setting (config/attributes) for the user-facing export_drawings tool:
# standard layers, empty file prefix. Python patches its format/version/output dir
# per call. The export macro selects it by name.
EXPORT_BASE_SETTING = "TEKLA_MCP_EXPORT_BASE"

# Length a new section line sticks out past the part on each end, in sheet mm
SECTION_MARK_OVERHANG = 7.5
# Space between a new section view and the view it was cut from, in sheet mm
SECTION_VIEW_GAP = 10.0

# Base PDF print setting (config/attributes) for print_drawings. Python patches
# its paper size/orientation/multi-sheet tiling/output dir per drawing. The
# print macro selects it by name.
PDF_BASE_SETTING = "TEKLA_MCP_PDF_BASE"


def _describe_wrapped_object(wrapped: Any, attr_names: tuple[str, ...]) -> dict[str, Any]:
    """
    Build the shared descriptor fields for a wrapped model object.

    Reads each attribute in `attr_names`, omitting any that is missing or None,
    and appends the bolt sub-object for a `TeklaBoltGroup`. Shared by
    `_describe_model_object` and `_find_unmarked_in_view` so both describe an
    object the same way (omit-when-None policy, identical bolt fields).

    Args:
        wrapped: Wrapped model object
        attr_names: Attributes to read

    Returns:
        Descriptor fields
    """
    entry: dict[str, Any] = {}
    for attr in attr_names:
        try:
            value = getattr(wrapped, attr)
        except AttributeError:
            continue
        if value is not None:
            entry[attr] = value
    if isinstance(wrapped, TeklaBoltGroup):
        entry["bolt_standard"] = wrapped.bolt_standard
        entry["bolt_size"] = wrapped.bolt_size
        entry["bolt_count"] = wrapped.bolt_count
        entry["connected_parts"] = asdict(wrapped.connected_parts)
    return entry


def _describe_model_object(guid: str, model_obj: ModelObject) -> dict[str, Any]:
    """
    Build a lightweight record for a model object shown in a view (no geometry).

    Resolves name/profile/material/class via the model-object wrappers where the
    type is supported (parts, assemblies, reinforcement). Bolts additionally
    report their standard, size, count and connected parts. Types with no wrapper
    fall back to the raw object's name so nothing is dropped.

    Args:
        guid: Object GUID
        model_obj: Tekla model object

    Returns:
        Object record
    """
    # Use .NET type name (Beam, Column, etc.) as element_type identifier
    entry: dict[str, Any] = {"guid": guid, "element_type": type(model_obj).__name__}
    wrapped = wrap_model_object(model_obj)
    if wrapped is None:
        name = getattr(model_obj, "Name", None) or None
        if name is not None:
            entry["name"] = name
        return entry
    entry.update(_describe_wrapped_object(wrapped, ("name", "position", "profile", "material", "tekla_class")))
    return entry


def _main_part_guid(part: Part, cache: dict[int, str | None]) -> str | None:
    """
    Return the GUID of the main part of the top assembly or cast unit a part belongs to.

    A part in a sub-assembly, such as a lifting loop inside a cast unit, is the main
    part of that sub-assembly only, so the walk goes up to the top assembly first.

    Args:
        part: Tekla part
        cache: Assembly ID -> top main part GUID, filled as assemblies are read

    Returns:
        The main part GUID, None when the part has no assembly or it has no main part
    """
    assembly = part.GetAssembly()
    if assembly is None:
        return None
    key = assembly.Identifier.ID
    if key not in cache:
        top = assembly
        parent = top.GetAssembly()
        while parent is not None:
            top, parent = parent, parent.GetAssembly()
        main = top.GetMainPart()
        cache[key] = main.Identifier.GUID.ToString() if main is not None else None
    return cache[key]


@dataclass
class EmbeddedDetailPart:
    """
    A single member part of an embedded detail: its GUID and element type.
    """

    guid: str
    element_type: str


@dataclass
class EmbeddedDetail:
    """
    An embedded detail subassembly shown in a view.
    """

    guid: str
    name: str | None
    position: str | None
    element_type: str = "EmbeddedDetail"
    parts: list[EmbeddedDetailPart] = field(default_factory=list)


def _describe_embedded_detail(guid: str, assembly: TeklaAssembly) -> EmbeddedDetail:
    """
    Build an `EmbeddedDetail` record from an embedded detail subassembly.

    Args:
        guid: Assembly GUID
        assembly: Embedded detail assembly

    Returns:
        Embedded detail record
    """
    return EmbeddedDetail(guid=guid, name=assembly.name or None, position=assembly.position or None)


@dataclass
class _ResolvedViewItem:
    """
    A drawing-model-object resolved to its model object, with embedded-detail
    members promoted to the parent assembly.

    `assembly` is set only when this entry is a promoted embedded-detail member -
    `guid` is then the assembly's GUID while `model_obj` stays the member part.
    """

    model_obj: ModelObject
    guid: str
    assembly: TeklaAssembly | None = None
    # Drawing-side object in the view, the anchor a new mark is attached to
    drawing_obj: Any = None


def _resolve_view_model_objects(view: TeklaDrawingView, model: TeklaModel, promote_embedded_details: bool = True) -> tuple[list[_ResolvedViewItem], int, int]:
    """
    Enumerate the model objects shown in a view, resolving each `DrawingModelObject`
    to its model object and promoting embedded-detail members to the parent assembly.

    Shared by `get_view_objects` and `check_for_unmarked_objects` so both tools
    enumerate and resolve view objects the same way.

    Args:
        view: Drawing view to enumerate.
        model: Model used to resolve `ModelIdentifier.ID` to model objects.
        promote_embedded_details: Whether to detect and promote embedded-detail
            members. Callers that don't care about the `parts` category can skip
            this to save the extra `GetAssembly()`/`is_embedded_detail()` calls.

    Returns:
        Tuple of (resolved items, total_count, unresolved_count). `total_count`
        excludes `DrawingConnection` objects, `unresolved_count` counts objects
        whose model object could not be resolved.

    Raises:
        RuntimeError: If the view's model objects cannot be enumerated.
    """
    # Sheet view aggregates model objects from all child views - it has none of its own
    if view.is_sheet:
        return [], 0, 0

    drawing_objects = view.get_all_objects([DrawingModelObject])
    if drawing_objects is None:
        raise RuntimeError(f"Failed to enumerate model objects in view '{view.view_key}'. The view state may be corrupted or the connection lost.")

    total_count = sum(1 for o in drawing_objects if not isinstance(o, DrawingConnection))
    resolved: list[_ResolvedViewItem] = []
    unresolved_count = 0
    # The same model object can be referenced by multiple drawing objects (e.g. a
    # part and its weld marks), so cache lookups to avoid repeat SelectModelObject calls
    model_objects_by_id: dict[int, ModelObject | None] = {}

    for drawing_obj in drawing_objects:
        # Tekla components shown in a drawing view are internal
        # connection geometry, not structural parts. Skip them
        if isinstance(drawing_obj, DrawingConnection):
            continue
        identifier = getattr(drawing_obj, "ModelIdentifier", None)
        if identifier is None:
            unresolved_count += 1
            continue
        # The drawing-side ModelIdentifier carries a zero GUID, only its
        # integer ID maps to the model object
        object_id = int(identifier.ID)
        if object_id not in model_objects_by_id:
            model_objects_by_id[object_id] = model.get_object_by_id(object_id)
        model_obj = model_objects_by_id[object_id]
        if model_obj is None:
            unresolved_count += 1
            continue

        if promote_embedded_details:
            # Promote a part belonging to an embedded-detail subassembly to the
            # subassembly itself
            try:
                parent_assembly = model_obj.GetAssembly()
            except Exception as e:
                logger.debug("GetAssembly() failed for model object id %s: %s", identifier.ID, e)
                parent_assembly = None
            if parent_assembly is not None:
                wrapped_assembly = wrap_model_object(parent_assembly)
                if isinstance(wrapped_assembly, TeklaAssembly):
                    try:
                        if wrapped_assembly.is_embedded_detail():
                            resolved.append(
                                _ResolvedViewItem(
                                    model_obj=model_obj,
                                    guid=parent_assembly.Identifier.GUID.ToString(),
                                    assembly=wrapped_assembly,
                                    drawing_obj=drawing_obj,
                                )
                            )
                            continue
                    except Exception as e:
                        logger.debug("is_embedded_detail() failed for assembly id %s: %s", parent_assembly.Identifier.ID, e)

        resolved.append(_ResolvedViewItem(model_obj=model_obj, guid=model_obj.Identifier.GUID.ToString(), drawing_obj=drawing_obj))

    return resolved, total_count, unresolved_count


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_drawings(
    drawing_type: Annotated[DrawingType | None, Field(description="Filter by drawing type: G=GA, A=Assembly, W=SinglePart, C=CastUnit, M=Multidrawing")] = None,
    name_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter by drawing name")] = None,
    mark_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter by drawing mark")] = None,
    title1_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter by Title 1")] = None,
    title2_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter by Title 2")] = None,
    title3_filter: Annotated[dict[str, Any] | StringFilterOption | None, Field(description="Filter by Title 3")] = None,
) -> ToolResult:
    """
    Get drawings from Tekla model with optional filtering.

    Name, mark and title filters are constructed using `StringFilterOption`.
    Example: {"conditions": {"match_type": "Contains", "value": "floor"}}

    ## EXAMPLES
    # Get all CastUnit drawings
    {"drawing_type": "C"}

    # Get drawings with "floor" in name
    {
        "name_filter": {
            "conditions": {"match_type": "Contains", "value": "floor"}
        }
    }

    # Get drawings with mark starting with "HCS" or "W" (multiple conditions)
    {
        "mark_filter": {
            "conditions": [
                {"match_type": "Starts With", "value": "HCS"},
                {"match_type": "Starts With", "value": "W"}
            ],
            "logic": "OR"
        }
    }
    """
    name_filter = to_filter_option(name_filter, StringFilterOption)
    mark_filter = to_filter_option(mark_filter, StringFilterOption)
    title1_filter = to_filter_option(title1_filter, StringFilterOption)
    title2_filter = to_filter_option(title2_filter, StringFilterOption)
    title3_filter = to_filter_option(title3_filter, StringFilterOption)

    handler = TeklaDrawingHandler()
    filtered_drawings = handler.get_all_drawings()

    if drawing_type is not None:
        drawing_type = DrawingType(drawing_type)  # raises ValueError for invalid values
        filtered_drawings = [d for d in filtered_drawings if d.drawing_type == drawing_type]
    if name_filter:
        filtered_drawings = [d for d in filtered_drawings if matches_string_filter(d.name, name_filter)]
    if mark_filter:
        filtered_drawings = [d for d in filtered_drawings if matches_string_filter(d.mark, mark_filter)]
    if title1_filter:
        filtered_drawings = [d for d in filtered_drawings if matches_string_filter(d.title1, title1_filter)]
    if title2_filter:
        filtered_drawings = [d for d in filtered_drawings if matches_string_filter(d.title2, title2_filter)]
    if title3_filter:
        filtered_drawings = [d for d in filtered_drawings if matches_string_filter(d.title3, title3_filter)]

    marks = [d.mark for d in filtered_drawings]
    logger.info("Found %s drawings matching filters", len(marks))

    return ToolResult(
        structured_content={
            "status": "success",
            "matched_count": len(marks),
            "marks": marks,
        }
    )


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_drawings_properties(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to read. Omit for the drawings selected in the Document Manager, empty for none")] = None,
) -> ToolResult:
    """
    Get properties of drawings by their marks.

    Marks that match no drawing are listed in `missing_marks` and the status is 'partial'.
    """
    handler = TeklaDrawingHandler()
    missing_marks: list[str] = []
    if marks is None:
        target_drawings = handler.get_drawings_by_marks(None)
    else:
        # Read-only, so return what was found instead of failing the whole call on one wrong mark
        target_drawings, missing_marks = handler.find_drawings_by_marks(marks) if marks else ([], [])
        if missing_marks and not target_drawings:
            raise ValueError(f"Drawing(s) not found: {missing_marks}. Use `get_drawings` to list valid marks.")

    drawings_data = [d.to_dict() for d in target_drawings]
    logger.info("Retrieved properties for %s drawings, %d marks not found", len(drawings_data), len(missing_marks))

    result: dict[str, Any] = {
        "status": "partial" if missing_marks else "success",
        "selected_count": len(drawings_data),
        "drawings": drawings_data,
        "missing_marks": missing_marks,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing read"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_drawings_properties(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to update. Omit for the drawings selected in the Document Manager, empty for none")] = None,
    name: Annotated[str | None, Field(description="Drawing name")] = None,
    title1: Annotated[str | None, Field(description="First drawing title")] = None,
    title2: Annotated[str | None, Field(description="Second drawing title")] = None,
    title3: Annotated[str | None, Field(description="Third drawing title")] = None,
    user_properties: Annotated[
        dict[str, Any],
        Field(
            description="Dictionary of user-defined attribute names (up to 19 characters) and values. Pass numbers for number UDAs and strings for text UDAs. An option list UDA takes the 0-based index of its entry"
        ),
    ] = {},
) -> ToolResult:
    """
    Sets properties and user-defined attributes (UDAs) on drawings by their marks.

    Does not require any drawing to be open.
    """
    handler = TeklaDrawingHandler()
    target_drawings = handler.get_drawings_by_marks(marks)
    # Values to write, not a scope list: an empty dict writes no UDAs
    user_properties_or_none = user_properties or None

    total_changes: dict[str, int] = {
        "name": 0,
        "title1": 0,
        "title2": 0,
        "title3": 0,
        "udas": 0,
    }
    modified_count = 0
    property_errors: list[dict[str, Any]] = []

    for drawing in target_drawings:
        try:
            changes = drawing.set_properties(
                name=name,
                title1=title1,
                title2=title2,
                title3=title3,
                user_properties=user_properties_or_none,
            )
            elem_errors: list[dict[str, Any]] = changes.pop("errors", [])
            for key, value in changes.items():
                if key in total_changes:
                    total_changes[key] += value
            if any(v > 0 for v in changes.values()):
                modified_count += 1
                if not drawing.modify():
                    elem_errors.append({"property": "modify", "reason": "Modify() returned False"})
                elif not drawing.commit_changes():
                    elem_errors.append({"property": "commit", "reason": "CommitChanges() returned False"})
            if elem_errors:
                logger.warning("Property errors on drawing %s: %s", drawing.mark, elem_errors)
                property_errors.append({"mark": drawing.mark, "errors": elem_errors})
        except Exception as e:
            # A drawing that throws outright must still be reported, not silently
            # dropped - otherwise the tool can return success over a hard failure
            logger.exception("Failed to set properties on drawing %s", drawing.mark)
            property_errors.append({"mark": drawing.mark, "errors": [{"property": "exception", "reason": str(e)}]})

    if modified_count > 0 and property_errors:
        status = "partial"
        message = f"Modified {modified_count} drawing(s) with some errors"
    elif modified_count > 0:
        status = "success"
        message = f"Successfully modified {modified_count} drawing(s)"
    elif property_errors:
        status = "error"
        message = f"Failed to modify {len(property_errors)} drawing(s)"
    else:
        status = "warning"
        message = "No drawings were modified"

    logger.info("Set drawing properties result: %s — %s", status, message)
    result: dict[str, Any] = {
        "status": status,
        "message": message,
        "selected_count": len(target_drawings),
        "modified_count": modified_count,
        "changes_applied": total_changes,
        "property_errors": property_errors,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing updated"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_drawings_issue_state(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to issue or unissue. Omit for the drawings selected in the Document Manager, empty for none")] = None,
    action: Annotated[Literal["issue", "unissue"], Field(description="Whether to issue or unissue the drawings")] = "issue",
) -> ToolResult:
    """
    Issue or unissue drawings by their marks.

    This is a drawing list level action, it does not require any drawing to be open.
    """
    handler = TeklaDrawingHandler()
    target_drawings = handler.get_drawings_by_marks(marks)

    if action == "issue":
        action_fn = handler.issue_drawing
    elif action == "unissue":
        action_fn = handler.unissue_drawing
    else:
        raise ValueError(f"Invalid action '{action}'. Must be 'issue' or 'unissue'.")

    # IssueDrawing/UnissueDrawing act directly on the drawing list, unlike SetUserProperty -
    # no Modify()/CommitChanges() is needed or applicable here.
    modified_count = 0
    errors: list[dict[str, Any]] = []

    for drawing in target_drawings:
        try:
            if action_fn(drawing):
                modified_count += 1
            else:
                errors.append({"mark": drawing.mark, "error": f"{action.capitalize()}Drawing returned False"})
        except Exception as e:
            logger.exception("Failed to %s drawing %s", action, drawing.mark)
            errors.append({"mark": drawing.mark, "error": str(e)})

    if modified_count > 0 and errors:
        status = "partial"
        message = f"{action.capitalize()}d {modified_count} drawing(s) with some errors"
    elif modified_count > 0:
        status = "success"
        message = f"Successfully {action}d {modified_count} drawing(s)"
    elif errors:
        status = "error"
        message = f"Failed to {action} {len(errors)} drawing(s)"
    else:
        status = "warning"
        message = f"No drawings were {action}d"

    logger.info("Issue drawings result: %s — %s", status, message)
    result: dict[str, Any] = {
        "status": status,
        "message": message,
        "selected_count": len(target_drawings),
        "modified_count": modified_count,
        "errors": errors,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, f"No drawing marks given, nothing {action}d"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def update_drawings(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to update. Omit for the drawings selected in the Document Manager, empty for none")] = None,
) -> ToolResult:
    """
    Update drawings by their marks, refreshing them from the model.

    Numbering must be up to date before calling this tool.
    """
    handler = TeklaDrawingHandler()
    target_drawings = handler.get_drawings_by_marks(marks)

    # UpdateDrawing acts directly on the drawing list, unlike SetUserProperty -
    # no Modify()/CommitChanges() is needed or applicable here.
    modified_count = 0
    skipped_count = 0
    errors: list[dict[str, Any]] = []

    for drawing in target_drawings:
        try:
            if drawing.up_to_date_status == "DrawingIsUpToDate":
                skipped_count += 1
            elif handler.update_drawing(drawing):
                modified_count += 1
            else:
                errors.append({"mark": drawing.mark, "error": "UpdateDrawing returned False - the drawing may be active, locked, or numbering may be out of date"})
        except Exception as e:
            logger.exception("Failed to update drawing %s", drawing.mark)
            errors.append({"mark": drawing.mark, "error": str(e)})

    if modified_count > 0 and errors:
        status = "partial"
        message = f"Updated {modified_count} drawing(s) with some errors"
    elif modified_count > 0:
        status = "success"
        message = f"Successfully updated {modified_count} drawing(s)"
        if skipped_count > 0:
            message += f", {skipped_count} already up to date"
    elif errors:
        status = "error"
        message = f"Failed to update {len(errors)} drawing(s)"
    else:
        status = "success"
        message = f"All {skipped_count} drawing(s) were already up to date"

    logger.info("Update drawings result: %s — %s", status, message)
    result: dict[str, Any] = {
        "status": status,
        "message": message,
        "selected_count": len(target_drawings),
        "modified_count": modified_count,
        "skipped_count": skipped_count,
        "errors": errors,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing updated"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def delete_drawings(
    marks: Annotated[list[str], Field(description="Marks of the drawings to delete, at least one. The Document Manager selection is never used", min_length=1)],
    drawing_type: Annotated[
        DrawingType | None,
        Field(description="Delete only drawings of this type: G=GA, A=Assembly, W=SinglePart, C=CastUnit, M=Multidrawing. Needed when a mark is shared by drawings of several types"),
    ] = None,
) -> ToolResult:
    """
    Delete whole drawings by their marks.

    There is no preview and no undo. The model objects the drawings were made for are not touched.
    Nothing is deleted if any mark has no drawing, matches more than one drawing, belongs to the active drawing or is issued.
    """
    if not marks:
        raise ValueError("No drawing marks given. Pass the marks of the drawings to delete")
    handler = TeklaDrawingHandler()
    target_drawings = handler.get_drawings_by_marks(marks)

    if drawing_type is not None:
        drawing_type = DrawingType(drawing_type)  # raises ValueError for invalid values
        target_drawings = [d for d in target_drawings if d.drawing_type == drawing_type]
        missing = sorted(set(marks) - {d.mark for d in target_drawings})
        if missing:
            raise ValueError(f"No drawing of type '{drawing_type}' with mark(s) {missing}, nothing was deleted.")

    # Marks repeat across drawing types, and there is no undo for deleting the wrong one
    types_by_mark: dict[str, list[str]] = {}
    for drawing in target_drawings:
        types_by_mark.setdefault(drawing.mark, []).append(drawing.drawing_type)
    shared = {mark: types for mark, types in types_by_mark.items() if len(types) > 1}
    if shared:
        hint = "Pass `drawing_type` to pick one. Drawings of the same type have to be deleted in Tekla." if drawing_type is None else "Delete these in Tekla."
        raise ValueError(f"Mark(s) match more than one drawing (mark: types) {shared}, nothing was deleted. {hint}")

    # An issued drawing carries its issue history, so it has to be unissued on purpose first
    issued = [d.mark for d in target_drawings if d.is_issued]
    if issued:
        raise ValueError(f"Drawing(s) {issued} are issued. Unissue them with `set_drawings_issue_state` before deleting.")

    # A drawing that is open cannot be deleted, so ask for it to be closed instead of closing it silently
    active = handler.get_active_drawing()
    if active is not None and (active.mark, active.drawing_type) in {(d.mark, d.drawing_type) for d in target_drawings}:
        raise RuntimeError(f"Drawing '{active.mark}' is open. Close it with `close_drawing` before deleting it.")

    deleted: list[str] = []
    errors: list[dict[str, Any]] = []
    for drawing in target_drawings:
        mark = drawing.mark
        try:
            if drawing.delete():
                deleted.append(mark)
            else:
                errors.append({"mark": mark, "error": "Delete returned False - the drawing may be locked"})
        except Exception as e:
            logger.exception("Failed to delete drawing %s", mark)
            errors.append({"mark": mark, "error": str(e)})

    if deleted and errors:
        status = "partial"
        message = f"Deleted {len(deleted)} drawing(s) with some errors"
    elif deleted:
        status = "success"
        message = f"Deleted {len(deleted)} drawing(s)"
    else:
        status = "error"
        message = f"Failed to delete {len(errors)} drawing(s)"

    logger.info("Delete drawings result: %s - %s", status, message)
    return ToolResult(structured_content={"status": status, "message": message, "deleted_marks": deleted, "errors": errors})


# Drawing class, settings file extension and the property that names the drawing model object, per drawing type
_DRAWING_TYPES: dict[str, tuple[type, str, str]] = {
    "assembly": (AssemblyDrawing, ".ad", "AssemblyIdentifier"),
    "single_part": (SinglePartDrawing, ".wd", "PartIdentifier"),
    "cast_unit": (CastUnitDrawing, ".cud", "CastUnitIdentifier"),
}

# Concrete assemblies get a cast-unit drawing, steel and timber ones an assembly drawing
_CAST_UNIT_ASSEMBLY_TYPES = (Assembly.AssemblyTypeEnum.PRECAST_ASSEMBLY, Assembly.AssemblyTypeEnum.IN_SITU_ASSEMBLY)
_STEEL_ASSEMBLY_TYPES = (Assembly.AssemblyTypeEnum.STEEL_ASSEMBLY, Assembly.AssemblyTypeEnum.TIMBER_ASSEMBLY)


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_drawings(
    guids: Annotated[list[str] | None, Field(description="GUIDs of parts or assemblies. Omit for the current selection, empty for none")] = None,
    assembly_settings: Annotated[str, Field(description="Saved assembly drawing properties ('.ad') for steel and timber assemblies")] = "standard",
    cast_unit_settings: Annotated[str, Field(description="Saved cast unit drawing properties ('.cud') for concrete elements")] = "standard",
    single_part_settings: Annotated[str, Field(description="Saved single-part drawing properties ('.wd') for steel and timber parts")] = "standard",
) -> ToolResult:
    """
    Create drawings for parts or assemblies.

    The drawing type follows each object: a steel or timber part gets a single-part drawing,
    a concrete element or any non-steel part of it a cast-unit drawing, a steel or timber
    assembly an assembly drawing. Rebar and unknown assemblies are skipped.

    Objects with the same position share one drawing, positions that already have one are
    skipped. Numbering must be up to date and no drawing may be open. A call over the
    configured limit creates nothing. Results use the GUIDs given.

    Settings apply per drawing type. For different settings, e.g. walls and hollow core
    slabs, call once per group with its `guids`.
    """
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        raise RuntimeError("A drawing is open. Close it with `close_drawing` before creating drawings.")

    model = TeklaModel()
    skipped: list[dict[str, Any]] = []
    if guids is not None:
        found, _, missing = model.resolve_guids(guids)
        skipped += [{"guid": guid, "reason": "not_found"} for guid in missing]
        raw_objects = list(found)
    else:
        raw_objects = list(model.get_selected_objects())

    # Pick the drawing type and the object it is made for, once per type and object, with the GUID the caller gave
    targets: dict[tuple[str, int], tuple[TeklaPart | TeklaAssembly, str]] = {}
    for raw in raw_objects:
        wrapped = wrap_model_object(raw)
        entry = {"guid": normalize_guid(raw.Identifier.GUID.ToString()), "type": type(raw).__name__}
        part = wrapped if isinstance(wrapped, TeklaPart) else None
        if isinstance(wrapped, TeklaAssembly):
            assembly: TeklaAssembly | None = wrapped
        elif part is not None:
            assembly = part.get_top_level_assembly()
        else:
            skipped.append({**entry, "reason": "not_a_part_or_assembly"})
            continue
        in_cast_unit = assembly is not None and assembly.model_object.GetAssemblyType() in _CAST_UNIT_ASSEMBLY_TYPES
        target: TeklaPart | TeklaAssembly | None
        if part is not None and (not in_cast_unit or part.get_report_property("MATERIAL_TYPE") == "STEEL"):
            drawing_type, target = "single_part", part
        elif in_cast_unit:
            drawing_type, target = "cast_unit", assembly
        elif assembly is not None and assembly.model_object.GetAssemblyType() in _STEEL_ASSEMBLY_TYPES:
            drawing_type, target = "assembly", assembly
        else:
            assembly_type = assembly.model_object.GetAssemblyType() if assembly is not None else None
            skipped.append({**entry, "reason": "unsupported_assembly_type", "assembly_type": str(assembly_type)})
            continue
        if target is None:
            continue
        key = (drawing_type, target.id)
        if key in targets:
            # E.g. two parts of one cast unit, the drawing is reported once under the first
            skipped.append({**entry, "reason": "same_position_as", "other_guid": targets[key][1]})
        else:
            targets[key] = (target, entry["guid"])

    # Objects that already have a drawing, by drawing type and object ID
    existing: dict[tuple[str, int], str] = {}
    if targets:
        for drawing in handler.get_all_drawings():
            for drawing_type, (drawing_class, _, identifier_property) in _DRAWING_TYPES.items():
                if isinstance(drawing.drawing, drawing_class):
                    existing[(drawing_type, getattr(drawing.drawing, identifier_property).ID)] = drawing.mark

    # Decide what to create before creating anything, so the checks below see the whole batch
    to_create: list[tuple[str, TeklaPart | TeklaAssembly, dict[str, Any]]] = []
    # Positions handled in this call, as the IDs of all objects with that position
    covered: dict[tuple[str, int], str] = {}
    max_new_drawings = get_max_new_drawings()
    for (drawing_type, target_id), (target, guid) in targets.items():
        entry = {"guid": guid, "position": target.position, "drawing_type": drawing_type}
        if not Operation.IsNumberingUpToDate(target.model_object):
            skipped.append({**entry, "reason": "numbering_not_up_to_date"})
            continue
        if (drawing_type, target_id) in covered:
            skipped.append({**entry, "reason": "same_position_as", "other_guid": covered[(drawing_type, target_id)]})
            continue
        # The similar objects do not include the object itself
        same_position = {target_id} | {obj.Identifier.ID for obj in Operation.GetSimilarNumberedObjects(target.model_object)}
        covered.update(dict.fromkeys(((drawing_type, obj_id) for obj_id in same_position), entry["guid"]))
        existing_mark = next((existing[(drawing_type, obj_id)] for obj_id in same_position if (drawing_type, obj_id) in existing), None)
        if existing_mark is not None:
            skipped.append({**entry, "reason": "has_drawing", "drawing_mark": existing_mark})
            continue
        to_create.append((drawing_type, target, entry))
        # Stop checking once over the limit, the rest of a huge selection would only cost time
        if len(to_create) > max_new_drawings:
            raise ValueError(
                f"More than {max_new_drawings} drawings would be created for these {len(raw_objects)} objects, at most {max_new_drawings} per call. "
                "Nothing was created. Pass a part of the objects with `guids`, their GUIDs come from `get_elements_properties`."
            )

    settings = {"assembly": assembly_settings, "cast_unit": cast_unit_settings, "single_part": single_part_settings}
    for drawing_type in sorted({item[0] for item in to_create}):
        require_attribute_file(settings[drawing_type], _DRAWING_TYPES[drawing_type][1], f"`{drawing_type}_settings`")

    created: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for drawing_type, target, entry in to_create:
        try:
            drawing = _DRAWING_TYPES[drawing_type][0](target.model_object.Identifier, settings[drawing_type])
            if drawing.Insert():
                created.append({**entry, "drawing_mark": drawing.Mark or None})
            else:
                failed.append({**entry, "reason": "Tekla refused the drawing without a reason (Insert returned False)"})
        except Exception as e:
            logger.exception("Failed to create %s drawing for %s", drawing_type, entry["guid"])
            # The first line is Tekla's message, the rest is the .NET stack trace
            failed.append({**entry, "reason": next(iter(str(e).splitlines()), "") or type(e).__name__})

    if created and (failed or skipped):
        status = "partial"
    elif created:
        status = "success"
    elif failed:
        status = "error"
    else:
        status = "warning"
    message = f"Created {len(created)} drawing(s), skipped {len(skipped)}, failed {len(failed)}"

    logger.info("create_drawings: %s", message)
    result: dict[str, Any] = {"status": status, "message": message, "created": created, "skipped": skipped, "failed": failed}
    return ToolResult(structured_content=flag_empty_scope(result, guids, "No GUIDs given, nothing created"))


def _wait_for_new_files(directory: Path, pattern: str, before: set[Path], expected_count: int, timeout: float, *, wait_message: str | None = None) -> list[Path]:
    """
    Wait for at least `expected_count` new files matching `pattern` in `directory`.

    Diffs against the `before` snapshot, polling every 2 seconds until either
    `expected_count` new files appear or `timeout` seconds elapse. Tolerates
    `directory` not existing yet (treated as zero matches).

    Args:
        directory: Directory to watch for new files.
        pattern: Glob pattern to match within `directory`, e.g. '*.pdf'.
        before: Snapshot of pre-existing matching files, excluded from the result.
        expected_count: Number of new files to wait for.
        timeout: Max seconds to wait.
        wait_message: If given, logged once if the wait loop actually has to run.

    Returns:
        Sorted list of new file paths found - may have fewer than
        `expected_count` entries if the timeout elapses first.
    """

    def _scan() -> list[Path]:
        """
        List new files matching the pattern.

        Returns:
            New files, sorted
        """
        return sorted(set(directory.glob(pattern)) - before) if directory.is_dir() else []

    produced = _scan()
    if len(produced) < expected_count:
        if wait_message:
            logger.info(wait_message)
        deadline = time.time() + timeout
        while len(produced) < expected_count and time.time() < deadline:
            time.sleep(2)
            produced = _scan()
    return produced


def _check_macro_result(result_file: Path, macro_name: str) -> None:
    """
    Raise if a Document Manager macro did not report success in its result file.

    The print and export macros write 'OK' or 'ERROR: <reason>' once they finish,
    because a macro has no other way to hand a failure back to the caller.

    Args:
        result_file: Result file the macro writes next to its `.tmp` input.
        macro_name: Macro file name, used in the error message.

    Raises:
        RuntimeError: If the result file is missing or does not say 'OK'.
    """
    if not result_file.exists():
        raise RuntimeError(f"Macro '{macro_name}' finished without writing '{result_file.name}'.")
    result = result_file.read_text(encoding="utf-8-sig").strip()
    if result != "OK":
        raise RuntimeError(f"Macro '{macro_name}' failed: {result.removeprefix('ERROR: ')}")


def _close_print_dialog() -> None:
    """Close the Document Manager print dialog after a print, logging on failure."""
    close_result = run_macro(macro_name="TeklaMCPClosePrintDialog.cs")
    if close_result.structured_content.get("status") != "success":
        logger.warning("Failed to close print dialog after print")
        return
    # Wait so the next tool call does not find Tekla still busy with this macro
    wait_for_macro("TeklaMCPClosePrintDialog.cs")


def _run_print_macro(model_path: str, setting_name: str, marks: list[str], poll: Callable[[], _T]) -> _T:
    """
    Run the shared print macro for `marks` using the named print setting.

    Writes `print.tmp` (a `SETTING=<name>` line plus one mark per line) for the
    macro to consume, runs the macro and waits for it to finish, then calls
    `poll` to verify the output. Always closes the print dialog afterwards,
    after `poll` returns (closing earlier would cancel the print) or fails, so
    the next call doesn't hit an already-open dialog.

    Args:
        model_path: Path to the open Tekla model.
        setting_name: Print setting to select in the Document Manager.
        marks: Drawing marks to search and select.
        poll: Callback run after the macro to verify/collect output. Its return
            value is returned to the caller.

    Returns:
        Whatever `poll` returns.

    Raises:
        RuntimeError: If the print macro fails.
    """
    ensure_macro_installed("TeklaMCPPrintDrawings.cs", category="modeling")
    ensure_macro_installed("TeklaMCPClosePrintDialog.cs", category="modeling")

    data_dir = get_mcp_data_dir(model_path)
    print_file = data_dir / "print.tmp"
    result_file = data_dir / "print.result"
    result_file.unlink(missing_ok=True)
    print_file.write_text(f"SETTING={setting_name}\n" + "\n".join(marks), encoding="utf-8")

    macro_started = False
    try:
        macro_result = run_macro(macro_name="TeklaMCPPrintDrawings.cs")
        if macro_result.structured_content.get("status") != "success":
            raise RuntimeError("Print macro failed. Ensure the print setting exists in Document Manager.")
        macro_started = True
        # RunMacro only starts the macro. It reads `print.tmp` and drives the dialog up to
        # the Print click, so deleting the file or closing the dialog before it ends breaks it
        wait_for_macro("TeklaMCPPrintDrawings.cs")
        _check_macro_result(result_file, "TeklaMCPPrintDrawings.cs")
        return poll()
    finally:
        print_file.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)
        if macro_started:
            _close_print_dialog()


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def print_drawings(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to print. Omit for the drawings selected in the Document Manager, empty for none")] = None,
    print_settings: Annotated[str | None, Field(description="Name of a customer '.PdfPrintOptions.xml' print setting. When set, size auto-detection is skipped and the setting is used as-is")] = None,
) -> ToolResult:
    """
    Print drawings to PDF via the Document Manager print macro.

    Two modes: with `print_settings`, the named setting is used as-is. Without
    it, paper size, orientation and multi-sheet tiling (A0-A4, or a clean
    tiling of one) are auto-detected per drawing, and drawings sharing the
    same detected size are batched into a single macro call.
    """
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        raise RuntimeError("A drawing is currently open. Close it first with `close_drawing` before exporting.")

    target_drawings = handler.get_drawings_by_marks(marks)

    model_path = TeklaModel().model_path
    raw_dir = get_export_output_dir()
    output_dir = resolve_model_relative_dir(raw_dir, model_path)
    if not Path(output_dir).is_dir():
        raise ValueError(f"Output directory '{output_dir}' does not exist")

    customer_setting = print_settings or get_default_print_settings()
    if customer_setting:
        # Strip .PdfPrintOptions.xml if the user included it, then verify it exists.
        # `get_available_attribute_files` strips only the trailing `.xml`, so its
        # results still carry the `.PdfPrintOptions` suffix - strip that too
        setting_stem = customer_setting.removesuffix(PDF_PRINT_OPTIONS_EXTENSION)
        # The list is cached, so a setting saved since it was read needs a fresh scan
        refresh_attribute_files()
        available = sorted({name.removesuffix(".PdfPrintOptions") for name in get_available_attribute_files(PDF_PRINT_OPTIONS_EXTENSION)})
        if setting_stem not in available:
            raise ValueError(f"Print settings '{customer_setting}' not found. Available settings: {available}")

        expected_marks = [d.mark for d in target_drawings]
        if expected_marks:
            _run_print_macro(model_path, setting_stem, expected_marks, lambda: None)
        named_result: dict[str, Any] = {
            "status": "success",
            "message": f"Print submitted for {len(expected_marks)} drawing(s) using settings '{setting_stem}'. Output location is defined by the settings.",
            "settings": setting_stem,
            "total": len(expected_marks),
            "marks": expected_marks,
        }
        return ToolResult(structured_content=flag_empty_scope(named_result, marks, "No drawing marks given, nothing printed"))

    base_xml = (get_config_dir() / "attributes" / f"{PDF_BASE_SETTING}{PDF_PRINT_OPTIONS_EXTENSION}").read_text(encoding="utf-8")
    # OutputToSingleFile is a user-adjustable field on the base setting (see
    # docs/configuration.md), never patched per call - a successful combined
    # print produces one file regardless of how many drawings are in the batch
    single_file_output = pdf_print_options_outputs_single_file(base_xml)

    produced_files: list[Path] = []
    errors: dict[str, str] = {}
    warnings: list[dict[str, Any]] = []

    # Group drawings by detected paper size/orientation/multi-sheet signature so
    # drawings sharing the same settings print together in one macro call.
    # Tekla produces exactly one PDF per drawing regardless of tile count - a
    # multi-sheet drawing's tiles become pages within that one file, not
    # separate files. Filenames cannot be reliably attributed back to a
    # specific mark within a batch, so results are reported at the batch
    # level (`files`), with true per-mark failures in `errors` and batch-level
    # file-count shortfalls in `warnings`
    groups: dict[tuple[str, bool, str], list[TeklaDrawing]] = {}
    for drawing in target_drawings:
        sheet_width, sheet_height = drawing.sheet_size

        paper_size = map_sheet_size_to_paper_size(sheet_width, sheet_height)
        is_multi_sheet = False
        if paper_size is None:
            # Single standard size didn't match - check if it's a clean tiling
            # of multiple standard sheets
            grid = detect_sheet_grid(sheet_width, sheet_height)
            if grid is None:
                logger.warning("Format not supported for drawing %s (size: %sx%s mm)", drawing.mark, sheet_width, sheet_height)
                errors[drawing.mark] = f"Format not supported: sheet size {sheet_width}x{sheet_height} mm does not match A0-A4 or a clean tiling of it"
                continue
            paper_size, _cols, _rows = grid
            is_multi_sheet = True

        # Multi-sheet tiles are only ever detected in landscape (see
        # `detect_sheet_grid`). Single sheets keep their actual orientation -
        # forcing Landscape unconditionally would print portrait sheets sideways
        orientation = "Landscape" if is_multi_sheet or sheet_width >= sheet_height else "Portrait"

        groups.setdefault((str(paper_size), is_multi_sheet, orientation), []).append(drawing)

    for (paper_size_str, is_multi_sheet, orientation), group_drawings in groups.items():
        group_marks = [d.mark for d in group_drawings]
        group_size = len(group_marks)
        try:
            # Patch and install the base setting with this group's detected
            # size/orientation/tiling, then let the macro select it by name
            patched = patch_pdf_print_options_xml(
                base_xml,
                paper_size=paper_size_str,
                orientation=orientation,
                multi_sheet=is_multi_sheet,
                multi_sheet_order="LeftToRightTopToBottom",
                output_dir=raw_dir,
            )
            install_export_settings_content(model_path, f"{PDF_BASE_SETTING}{PDF_PRINT_OPTIONS_EXTENSION}", patched)

            before_files = set(Path(output_dir).glob("*.pdf"))
            # A combined file setting always produces one file regardless of
            # batch size. Otherwise it's exactly one file per drawing
            expected_files = 1 if single_file_output else group_size

            def _poll() -> list[Path]:
                """
                Wait for the printed PDF files to appear.

                Returns:
                    New PDF files in the output folder
                """
                return _wait_for_new_files(Path(output_dir), "*.pdf", before_files, expected_files, get_export_timeout())

            logger.info("Printing %d drawing(s) [%s, %s, multi_sheet=%s, single_file=%s] -> %s", group_size, paper_size_str, orientation, is_multi_sheet, single_file_output, output_dir)
            produced = _run_print_macro(model_path, PDF_BASE_SETTING, group_marks, _poll)

            produced_files.extend(produced)
            if len(produced) < expected_files:
                # A file-count shortfall cannot be attributed to specific marks
                # in the batch - some of these drawings may well have printed.
                # Report it once at the batch level instead of fabricating an
                # identical error for every mark in the group
                message = f"Expected {expected_files} file(s) for {group_size} drawing(s), found {len(produced)} in the output folder."
                logger.warning("Group [%s, %s, multi_sheet=%s]: %s", paper_size_str, orientation, is_multi_sheet, message)
                warnings.append(
                    {
                        "marks": group_marks,
                        "paper_size": paper_size_str,
                        "orientation": orientation,
                        "multi_sheet": is_multi_sheet,
                        "expected_files": expected_files,
                        "found_files": len(produced),
                        "message": message,
                    }
                )

        except Exception as e:
            logger.error("Failed to print group [%s, %s, multi_sheet=%s]: %s", paper_size_str, orientation, is_multi_sheet, str(e))
            for mark in group_marks:
                errors[mark] = str(e)

    exported_count = len(target_drawings) - len(errors)
    if not errors and not warnings:
        status = "success"
    elif exported_count > 0:
        status = "partial"
    else:
        status = "error"

    result: dict[str, Any] = {
        "status": status,
        "output_folder": raw_dir,
        "total": len(target_drawings),
        "exported": exported_count,
        "files": sorted(p.name for p in produced_files),
        "warnings": warnings,
        "errors": errors,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing printed"))


def _close_export_dialog() -> None:
    """Close the Document Manager export dialog after an export, logging on failure."""
    close_result = run_macro(macro_name="TeklaMCPCloseExportDialog.cs")
    if close_result.structured_content.get("status") != "success":
        logger.warning("Failed to close export dialog after export")
        return
    # Wait so the next tool call does not find Tekla still busy with this macro
    wait_for_macro("TeklaMCPCloseExportDialog.cs")


def _run_export_macro(model_path: str, setting_name: str, marks: list[str], poll: Callable[[], _T]) -> _T:
    """
    Run the shared export macro for `marks` using the named export setting.

    Writes `export.tmp` (a `SETTING=<name>` line plus one mark per line) for the
    macro to consume, runs the macro and waits for it to finish, then calls
    `poll` to verify the output. Always closes the export dialog afterwards,
    after `poll` returns (closing earlier would cancel the export) or fails, so
    the next call doesn't hit an already-open dialog.

    Args:
        model_path: Path to the open Tekla model.
        setting_name: Export setting to select in the Document Manager.
        marks: Drawing marks to search and select.
        poll: Callback run after the macro to verify/collect output. Its return
            value is returned to the caller.

    Returns:
        Whatever `poll` returns.

    Raises:
        RuntimeError: If the export macro fails.
    """
    ensure_macro_installed("TeklaMCPExportDrawings.cs", category="modeling")
    ensure_macro_installed("TeklaMCPCloseExportDialog.cs", category="modeling")

    data_dir = get_mcp_data_dir(model_path)
    export_file = data_dir / "export.tmp"
    result_file = data_dir / "export.result"
    result_file.unlink(missing_ok=True)
    export_file.write_text(f"SETTING={setting_name}\n" + "\n".join(marks), encoding="utf-8")

    macro_started = False
    try:
        macro_result = run_macro(macro_name="TeklaMCPExportDrawings.cs")
        if macro_result.structured_content.get("status") != "success":
            raise RuntimeError("Export macro failed. Ensure the export setting exists in Document Manager.")
        macro_started = True
        # RunMacro only starts the macro. It reads `export.tmp` and drives the dialog up to
        # the Export click, so deleting the file or closing the dialog before it ends breaks it
        wait_for_macro("TeklaMCPExportDrawings.cs")
        _check_macro_result(result_file, "TeklaMCPExportDrawings.cs")
        return poll()
    finally:
        export_file.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)
        if macro_started:
            _close_export_dialog()


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def export_drawings(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to export. Omit for the drawings selected in the Document Manager, empty for none")] = None,
    drawing_format: Annotated[DrawingExportFormat, Field(description="Output format: dxf, dwg or dgn")] = DrawingExportFormat.DWG,
    version: Annotated[DrawingExportVersion | None, Field(description="AutoCAD version: 2000, 2004, 2007, 2010 or 2013. Defaults to 2010")] = None,
    export_settings: Annotated[str | None, Field(description="Name of a customer '.dwgsetting' export setting. When set, format/version are ignored and the setting is used as-is")] = None,
) -> ToolResult:
    """
    Export drawings via the Document Manager export macro.

    Two modes: with `export_settings`, the named setting is used as-is. Without
    it, the base setting is patched with `drawing_format` and `version`.
    """
    # Coerce to enums so direct calls validate too (raises ValueError on bad values)
    drawing_format = DrawingExportFormat(drawing_format)
    if version is not None:
        version = DrawingExportVersion(version)

    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        raise RuntimeError("A drawing is currently open. Close it first with `close_drawing` before exporting.")

    target_drawings = handler.get_drawings_by_marks(marks)
    expected_marks = [d.mark for d in target_drawings]
    model_path = TeklaModel().model_path

    customer_setting = export_settings or get_default_export_settings()
    if customer_setting:
        mode = "named"
        setting_name = customer_setting

        # Strip .dwgsetting if the user included it, then verify it exists
        setting_stem = setting_name.removesuffix(DWGSETTING_EXTENSION)
        # The list is cached, so a setting saved since it was read needs a fresh scan
        refresh_attribute_files()
        available = get_available_attribute_files(DWGSETTING_EXTENSION)
        if setting_stem not in available:
            raise ValueError(f"Export settings '{setting_name}' not found. Available settings: {available}")
        output_dir: str | None = None
        ext: str | None = None
        version_label: str | None = None
    else:
        mode = "ongoing"
        setting_name = EXPORT_BASE_SETTING
        ext = FORMAT_TO_FILE_EXTENSION[drawing_format]
        resolved_version = version or DrawingExportVersion.V2010
        file_version = DWG_FILE_VERSION_MAP[resolved_version]
        version_label = resolved_version.value
        raw_dir = get_export_output_dir()
        output_dir = resolve_model_relative_dir(raw_dir, model_path)
        if not Path(output_dir).is_dir():
            raise ValueError(f"Output directory '{output_dir}' does not exist")
        # Patch the bundled base setting with the chosen format/version/output dir,
        # then install it into the model so the macro selects it by name.
        base_xml = (get_config_dir() / "attributes" / f"{EXPORT_BASE_SETTING}{DWGSETTING_EXTENSION}").read_text(encoding="utf-8")
        patched = patch_dwgsetting_xml(base_xml, file_extension=ext, file_version=file_version, output_dir=raw_dir)
        if expected_marks:
            install_export_settings_content(model_path, f"{EXPORT_BASE_SETTING}{DWGSETTING_EXTENSION}", patched)

    logger.info("export_drawings: %s mode, %d drawing(s), setting '%s'", mode, len(expected_marks), setting_name)

    # Snapshot existing files so we count only this run's new outputs - the
    # filename follows Tekla's own XS_DRAWING_PLOT_FILE_NAME_* advanced option
    # template (not configurable from here, see docs/reference.md), so we diff
    # rather than match by mark, and never delete the user's existing files.
    before_files: set[Path] = set()
    if output_dir is not None and ext and Path(output_dir).is_dir():
        before_files = set(Path(output_dir).glob(f"*{ext}"))

    def _poll() -> list[Path]:
        """
        Wait for the exported files to appear.

        Returns:
            New export files

        Raises:
            RuntimeError: If the output directory is missing
        """
        # Named-setting mode: the customer setting owns the output dir and naming,
        # which we cannot predict, so there is nothing to verify.
        if output_dir is None or not ext:
            return []
        out = Path(output_dir)
        if not out.is_dir():
            raise RuntimeError(f"Output directory '{output_dir}' not found after export.")
        expected = len(expected_marks)
        return _wait_for_new_files(out, f"*{ext}", before_files, expected, get_export_timeout(), wait_message=f"Waiting for {expected} export file(s) to appear in {output_dir}...")

    produced = _run_export_macro(model_path, setting_name, expected_marks, _poll) if expected_marks else []

    if mode == "named":
        result: dict[str, Any] = {
            "status": "success",
            "message": f"Export submitted for {len(expected_marks)} drawing(s) using settings '{setting_name}'. Output location is defined by the settings.",
            "settings": setting_name,
            "total": len(expected_marks),
            "marks": expected_marks,
        }
    else:
        status = "success" if len(produced) >= len(expected_marks) else "partial"
        result = {
            "status": status,
            "format": drawing_format.value,
            "version": version_label,
            "output_folder": raw_dir,
            "total": len(expected_marks),
            "exported": len(produced),
            "files": sorted(p.name for p in produced),
        }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing exported"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def open_drawing(
    mark: Annotated[str, Field(description="Drawing mark (from `get_drawings`)")],
) -> ToolResult:
    """
    Open a drawing in Tekla's drawing editor.

    Any currently open drawing must be closed first with `close_drawing`.
    """
    handler = TeklaDrawingHandler()

    if handler.get_active_drawing() is not None:
        raise RuntimeError("Another drawing is already open. Close it first with `close_drawing`.")
    if not mark:
        raise ValueError("Drawing mark is required")

    try:
        targets = handler.get_drawings_by_marks([mark])
    except ValueError:
        raise ValueError(f"No drawing found with mark '{mark}'. Use `get_drawings` to find valid marks.")

    target = targets[0]
    if not handler.set_active_drawing(target):
        raise RuntimeError(f"Failed to open drawing '{mark}'.")

    logger.info("Opened drawing %s", mark)
    return ToolResult(
        structured_content={
            "status": "success",
            "drawing_name": target.name,
            "drawing_mark": target.mark,
            "drawing_type": target.drawing_type,
        }
    )


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def close_drawing(
    save: Annotated[bool, Field(description="Save before closing")] = True,
) -> ToolResult:
    """
    Close the active drawing, saving by default.
    """
    handler = TeklaDrawingHandler()

    active = handler.require_active_drawing()

    mark = active.mark
    if not handler.close_active_drawing(save):
        action = "save and close" if save else "close without saving"
        raise RuntimeError(f"Failed to {action} drawing '{mark}'.")

    logger.info("Closed active drawing (saved=%s)", save)
    return ToolResult(structured_content={"status": "success", "drawing_is_saved": save})


def _resolve_drawing_views(handler: TeklaDrawingHandler, active: TeklaDrawing) -> tuple[list[Any], list[dict[str, Any]], int]:
    """
    Enumerate `active`'s views once: raw Tekla views, their dict form, and sheet count.

    Shared by `get_drawing_views` and `check_drawing_collisions` so both reuse
    one Tekla API enumeration instead of each doing their own.

    Args:
        handler: Drawing handler
        active: Active drawing

    Returns:
        Tuple of (Tekla views, view dicts, sheet count)
    """
    # Authoritative source for sheet_count/tiling math below - not guaranteed
    # identical to the sheet view's own width/height in the dict representation
    sheet_width, sheet_height = active.sheet_size

    tekla_views = handler.get_drawing_views()

    grid = detect_sheet_grid(sheet_width, sheet_height)
    if grid is not None:
        _, cols, rows = grid
        sheet_count = cols * rows
        tile_width = sheet_width / cols
        tile_height = sheet_height / rows
    else:
        sheet_count = 1
        cols, rows = 1, 1
        tile_width, tile_height = sheet_width, sheet_height

    view_list: list[dict[str, Any]] = []
    for v in tekla_views:
        if v.is_sheet:
            view_list.append(v.to_dict())
        else:
            fx, fy = v.frame_origin
            sheet_number = assign_sheet_number(fx, fy, v.width, v.height, tile_width, tile_height, cols, rows)
            view_list.append(v.to_dict(sheet_number=sheet_number))

    return tekla_views, view_list, sheet_count


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_drawing_views() -> ToolResult:
    """
    List all views in the active drawing.
    Returns view type, scale, position, size, and a unique `view_key`.
    Includes the sheet view (`is_sheet=true`).

    Use `view_key` for all follow-up calls.
    Use `open_drawing` first if no drawing is currently open.
    """
    handler = TeklaDrawingHandler()
    active = handler.require_active_drawing()
    _tekla_views, view_list, sheet_count = _resolve_drawing_views(handler, active)

    return ToolResult(
        structured_content={
            "status": "success",
            "sheet_count": sheet_count,
            "view_count": len(view_list),
            "views": view_list,
        }
    )


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_view_objects(
    view_key: Annotated[str, Field(description="View key (from `get_drawing_views`)")],
    limit: Annotated[int, Field(description="Max objects in the list", ge=1)] = 200,
) -> ToolResult:
    """
    List the model objects (parts, rebars, etc.) shown in a drawing view.

    Returns model objects only, NOT annotations (use `get_view_annotations` instead).
    Embedded detail subassemblies are reported once rather than as separate parts.
    Parts carry `is_main_part`, true for the main part of their top assembly or cast unit.
    Cuts (boolean cuts, fittings, cut planes, edge chamfers) are not drawing objects and are not listed.
    For the cuts of the listed parts use `select_elements_by_guid` with their GUIDs, then `get_elements_cut_parts`.
    """
    handler = TeklaDrawingHandler()
    handler.require_active_drawing()
    view = handler.get_view_by_key(view_key)
    model = TeklaModel()

    resolved, total_count, unresolved_count = _resolve_view_model_objects(view, model)

    objects: list[dict[str, Any] | EmbeddedDetail] = []
    embedded_details: dict[str, EmbeddedDetail] = {}
    returned_count = 0
    has_more = False
    seen_guids: set[str] = set()
    # Assembly ID -> GUID of its main part, read once per assembly
    main_guids: dict[int, str | None] = {}

    for item in resolved:
        if returned_count >= limit:
            has_more = True
            break

        if item.assembly is not None:
            # Promoted embedded-detail member - dedup its other parts but count them
            detail = embedded_details.get(item.guid)
            if detail is None:
                detail = _describe_embedded_detail(item.guid, item.assembly)
                embedded_details[item.guid] = detail
                objects.append(detail)
            part_guid = item.model_obj.Identifier.GUID.ToString()
            # Track individual parts so the client gets a part_count breakdown
            if part_guid not in {p.guid for p in detail.parts}:
                detail.parts.append(EmbeddedDetailPart(guid=part_guid, element_type=type(item.model_obj).__name__))
                returned_count += 1
            continue

        if item.guid in seen_guids:
            continue
        seen_guids.add(item.guid)
        try:
            entry = _describe_model_object(item.guid, item.model_obj)
            if isinstance(item.model_obj, Part):
                entry["is_main_part"] = _main_part_guid(item.model_obj, main_guids) == item.guid
            objects.append(entry)
            returned_count += 1
        except Exception as e:
            logger.debug("Failed to describe model object %s in view '%s': %s", item.guid, view_key, e)
            unresolved_count += 1

    logger.info("get_view_objects: view '%s' has %d model object(s), %d returned, %d unresolved", view_key, total_count, returned_count, unresolved_count)
    return ToolResult(
        structured_content={
            "status": "success",
            "view_key": view_key,
            "total_count": total_count,
            "returned_count": returned_count,
            "unresolved_count": unresolved_count,
            "objects": [{**asdict(o), "part_count": len(o.parts)} if isinstance(o, EmbeddedDetail) else o for o in objects],
            "limit": limit,
            "has_more": has_more,
        }
    )


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_view_annotations(
    view_key: Annotated[str, Field(description="View key (from `get_drawing_views`)")],
    type_filter: Annotated[
        Literal["all", "dimensions", "marks", "text", "graphics"],
        Field(description="Restrict to one annotation category. Counts then cover only that category instead of every annotation."),
    ] = "all",
    limit: Annotated[int, Field(description="Max annotations in the list", ge=1)] = 200,
) -> ToolResult:
    """
    Read the annotations (marks, dimensions, text) shown in a drawing view.

    Each annotation reports its content but no geometry/coordinates. A mark that shows no text is
    listed with a null `content`.
    """
    handler = TeklaDrawingHandler()
    handler.require_active_drawing()
    view = handler.get_view_by_key(view_key)

    type_filter_types = list(CATEGORY_TYPES[type_filter]) if type_filter != "all" else None
    all_objects = view.get_all_objects(type_filter_types)
    if all_objects is None:
        raise RuntimeError(f"Failed to enumerate objects in view '{view_key}'. The view state may be corrupted or the connection lost.")

    counts_by_category: dict[str, int] = {}
    annotations: list[dict[str, Any]] = []
    # Lazy: TeklaModel() is only needed for marks (target_guid resolution),
    # not for text/dimensions/graphics
    model: TeklaModel | None = None

    for obj in all_objects:
        category = categorize_drawing_object(obj)
        # Sheet view aggregates marks/dimensions from all child views - only show
        # text/graphics that belong to the sheet itself, regardless of type_filter
        if view.is_sheet and category not in ("text", "graphics"):
            continue
        if type_filter == "all" and category not in DEFAULT_ANNOTATION_CATEGORIES:
            continue
        # Iterate every object so the counts (and therefore has_more) reflect the
        # true total, but only collect up to `limit`. Resolving a mark's target
        # GUID is a model lookup, so only do it for marks we actually return.
        collecting = len(annotations) < limit and (type_filter == "all" or category == type_filter)
        if category == "marks" and collecting and model is None:
            model = TeklaModel()
        annotation = extract_annotation_content(obj, category, model if collecting else None)
        # Marks with no readable content (e.g. empty Mark.Content) are kept with a null content,
        # so what `delete_drawing_objects` matches is what is read here
        counts_by_category[category] = counts_by_category.get(category, 0) + 1
        if collecting:
            annotations.append(annotation)

    total_count = sum(counts_by_category.values())
    available = total_count if type_filter == "all" else counts_by_category.get(type_filter, 0)
    has_more = len(annotations) < available

    logger.info("get_view_annotations: view '%s' has %d annotation(s), %d returned", view_key, total_count, len(annotations))
    return ToolResult(
        structured_content={
            "status": "success",
            "view_key": view_key,
            "type_filter": type_filter,
            "total_count": total_count,
            "counts_by_category": counts_by_category,
            "returned_count": len(annotations),
            "annotations": annotations,
            "limit": limit,
            "has_more": has_more,
        }
    )


_REINFORCEMENT_TYPES = (BaseRebarGroup, RebarMesh, RebarStrand, SingleRebar)


def _classify_unmarked_category(model_obj: ModelObject) -> str | None:
    """
    Bucket a resolved model object into `parts`/`reinforcement`/`bolts`, or None if it is none of those.

    Args:
        model_obj: Tekla model object

    Returns:
        Category name or None
    """
    # BoltGroup covers every bolt arrangement (BoltArray, BoltXYList, BoltCircle)
    if isinstance(model_obj, BoltGroup):
        return "bolts"
    if isinstance(model_obj, _REINFORCEMENT_TYPES):
        return "reinforcement"
    if isinstance(model_obj, Part):
        return "parts"
    return None


def _collect_marked_units(view: TeklaDrawingView, model: TeklaModel, member_to_unit: dict[str, str]) -> set[str]:
    """
    Collect the GUIDs of the units that a mark in the view points at.

    Args:
        view: Drawing view
        model: Tekla model
        member_to_unit: Embedded-detail member part GUID -> owning assembly GUID, so a mark
            on any one member counts for the whole assembly

    Returns:
        GUIDs of the marked units

    Raises:
        RuntimeError: If the view's marks cannot be enumerated.
    """
    mark_objects = view.get_all_objects(list(CATEGORY_TYPES["marks"]))
    if mark_objects is None:
        raise RuntimeError(f"Failed to enumerate marks in view '{view.view_key}'. The view state may be corrupted or the connection lost.")

    marked_units: set[str] = set()
    for obj in mark_objects:
        if categorize_drawing_object(obj) != "marks":
            continue
        annotation = extract_annotation_content(obj, "marks", model)
        target_guid = annotation.get("target_guid")
        # A mark with no content shows nothing, so it does not count as marking the unit
        if target_guid is None or annotation.get("content") is None:
            continue
        marked_units.add(member_to_unit.get(target_guid, target_guid))
    return marked_units


def _find_unmarked_in_view(view: TeklaDrawingView, model: TeklaModel, wanted_categories: set[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """
    Diff one view's model objects against its marks, scoped to `wanted_categories`.

    Args:
        view: Drawing view
        model: Tekla model
        wanted_categories: Categories to check

    Returns:
        Tuple of (every checked unit, the subset with no mark, count of view
        objects that could not be resolved to a model object). The unresolved
        count is surfaced so a checker that quietly dropped objects does not
        report a clean result.

    Raises:
        RuntimeError: If the view's marks cannot be enumerated.
    """
    # Sheet view aggregates objects from all child views - it has none of its own
    if view.is_sheet:
        return [], [], 0

    resolved, _, unresolved_count = _resolve_view_model_objects(view, model, promote_embedded_details="parts" in wanted_categories)

    # A "unit" is one counted entity - a standalone object, or an embedded
    # detail folded into its parent assembly. Keyed by GUID.
    units: dict[str, dict[str, Any]] = {}
    # Member part guid -> owning embedded-detail assembly guid, so a mark on
    # any one member resolves to the assembly it belongs to
    member_to_unit: dict[str, str] = {}

    for item in resolved:
        if item.assembly is not None:
            member_to_unit[item.model_obj.Identifier.GUID.ToString()] = item.guid
            if item.guid not in units:
                units[item.guid] = {
                    "guid": item.guid,
                    "category": "parts",
                    "element_type": "EmbeddedDetail",
                    "mark_scope": "assembly",
                    "name": item.assembly.name or None,
                    "position": item.assembly.position or None,
                }
            continue

        if item.guid in units:
            continue
        category = _classify_unmarked_category(item.model_obj)
        if category not in wanted_categories:
            continue
        # wrap_model_object returns None for bolt groups other than BoltArray
        # (BoltXYList, BoltCircle) - they are still flagged, just without rich detail
        wrapped_obj = wrap_model_object(item.model_obj)
        unit: dict[str, Any] = {
            "guid": item.guid,
            "category": category,
            "element_type": type(item.model_obj).__name__,
            "mark_scope": "part",
        }
        # name/position (+ bolt fields) come from the shared describer so this tool
        # and get_view_objects describe an object identically. One object's failed
        # property read must not abort the whole view - get_view_objects degrades
        # the same way, so the object is still recorded as present (and unmarked)
        try:
            unit.update(_describe_wrapped_object(wrapped_obj, ("name", "position")))
        except Exception as e:
            logger.debug("Failed to describe object %s in view '%s': %s", item.guid, view.view_key, e)
        units[item.guid] = unit

    marked_units = _collect_marked_units(view, model, member_to_unit)

    all_units = list(units.values())
    unmarked = [unit for unit in all_units if unit["guid"] not in marked_units]
    return all_units, unmarked, unresolved_count


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def check_for_unmarked_objects(
    view_keys: Annotated[list[str] | None, Field(description="Views to check (from `get_drawing_views`). Omit for every non-sheet view, empty for none")] = None,
    categories: Annotated[
        list[Literal["all", "parts", "reinforcement", "bolts"]] | None, Field(description="Object categories to check. Omit or pass `all` for parts, reinforcement and bolts, empty for none")
    ] = None,
    limit: Annotated[int, Field(description="Max unmarked objects in the list", ge=1)] = 200,
) -> ToolResult:
    """
    Find parts, reinforcement and bolts with no mark pointing at them.

    A mark that shows nothing, for example one made with empty view mark settings, does not count as a mark.
    """
    handler = TeklaDrawingHandler()
    handler.require_active_drawing()
    model = TeklaModel()

    wanted_categories: set[str] = {"parts", "reinforcement", "bolts"} if categories is None or "all" in categories else set(categories)
    if not wanted_categories:
        views = []
    elif view_keys is None:
        views = [v for v in handler.get_drawing_views() if not v.is_sheet]
    else:
        views = [handler.get_view_by_key(view_key) for view_key in dict.fromkeys(view_keys)]

    counts_by_category: dict[str, dict[str, int]] = {category: {"total": 0, "missing": 0} for category in wanted_categories}
    unmarked: list[dict[str, Any]] = []
    unresolved_count = 0
    for view in views:
        all_units, view_unmarked, view_unresolved = _find_unmarked_in_view(view, model, wanted_categories)
        unresolved_count += view_unresolved
        for unit in all_units:
            counts_by_category[unit["category"]]["total"] += 1
        for unit in view_unmarked:
            counts_by_category[unit["category"]]["missing"] += 1
            unmarked.append({"view_key": view.view_key, **unit})

    has_more = len(unmarked) > limit
    unmarked = unmarked[:limit]

    logger.info("check_for_unmarked_objects: %d view(s) checked, %d unmarked object(s) found, %d unresolved", len(views), len(unmarked), unresolved_count)
    result: dict[str, Any] = {
        "status": "success",
        "view_keys_checked": [v.view_key for v in views],
        "categories_checked": sorted(wanted_categories),
        "counts_by_category": counts_by_category,
        "unresolved_count": unresolved_count,
        "unmarked": unmarked,
        "limit": limit,
        "has_more": has_more,
    }
    # Both lists can be empty: name the views then, since they are checked first
    if view_keys == []:
        flag_empty_scope(result, view_keys, "No views given, nothing checked")
    else:
        flag_empty_scope(result, categories, "No categories given, nothing checked")
    return ToolResult(structured_content=result)


CREATE_MARKS_MACRO = "TeklaMCPCreateMarks.cs"


@dataclass
class _MarkTarget:
    """
    A part, reinforcement or bolt unit in a view that a mark can be added to.

    `guids` holds every GUID a selector may name for the unit: its own, plus
    the member parts when it is an embedded detail. `drawing_objs` are the
    drawing objects to select for marking, for an embedded detail only those of
    its main part, so that the detail gets one mark and not one per member part.
    """

    guid: str
    element_type: str
    drawing_obj: Any
    guids: set[str] = field(default_factory=set)
    drawing_objs: list[Any] = field(default_factory=list)


def _find_mark_targets(view: TeklaDrawingView, model: TeklaModel) -> tuple[list[_MarkTarget], dict[str, str], int]:
    """
    List the units in a view that a mark can be attached to.

    Args:
        view: Drawing view
        model: Tekla model

    Returns:
        Tuple of (targets, member part GUID -> owning embedded-detail assembly GUID, count of
        view objects that could not be resolved to a model object).

    Raises:
        RuntimeError: If the view's model objects cannot be enumerated.
    """
    resolved, _, unresolved_count = _resolve_view_model_objects(view, model)

    targets: dict[str, _MarkTarget] = {}
    member_to_unit: dict[str, str] = {}
    main_objs: dict[str, list[Any]] = {}
    main_guids: dict[str, str | None] = {}
    for item in resolved:
        member_guid = item.model_obj.Identifier.GUID.ToString()
        if item.assembly is not None:
            member_to_unit[member_guid] = item.guid
            if item.guid not in main_guids:
                try:
                    main_guids[item.guid] = item.assembly.main_part.guid
                except ValueError:
                    main_guids[item.guid] = None
            if member_guid == main_guids[item.guid] and item.drawing_obj is not None:
                main_objs.setdefault(item.guid, []).append(item.drawing_obj)
        target = targets.get(item.guid)
        if target is not None:
            # The same object can have several drawing objects, the first one is the anchor
            target.guids.add(member_guid)
            if item.drawing_obj is not None:
                target.drawing_objs.append(item.drawing_obj)
            continue
        if item.drawing_obj is None or (item.assembly is None and _classify_unmarked_category(item.model_obj) is None):
            continue
        element_type = "EmbeddedDetail" if item.assembly is not None else type(item.model_obj).__name__
        targets[item.guid] = _MarkTarget(guid=item.guid, element_type=element_type, drawing_obj=item.drawing_obj, guids={item.guid, member_guid}, drawing_objs=[item.drawing_obj])
    # An embedded detail is marked on its main part. Without the main part in the view all members are used
    for guid, objs in main_objs.items():
        if guid in targets:
            targets[guid].drawing_objs = objs
    return list(targets.values()), member_to_unit, unresolved_count


def _resolve_group_selectors(groups: list[MarkGroup]) -> list[set[str] | None]:
    """
    Turn the groups of `add_marks` into the GUID sets they name.

    Args:
        groups: Mark groups

    Returns:
        One entry per group, the GUIDs it names or None for an `all` group.

    Raises:
        ValueError: If a group has no selector and is not `all`, mixes `all` with a selector,
            or an `all` group is not the last one.
    """
    wanted: list[set[str] | None] = []
    for index, group in enumerate(groups):
        has_selector = group.guids is not None or group.filter is not None or group.filter_name is not None
        if group.all:
            if has_selector:
                raise ValueError(f"Group {index} gives `all` together with a selector")
            if index != len(groups) - 1:
                raise ValueError("Only the last group can have `all`")
            wanted.append(None)
        elif not has_selector:
            raise ValueError(f"Group {index} names no objects. Give `guids`, `filter` or `filter_name`, or `all` to take the rest")
        else:
            wanted.append(_resolve_selected_guids(group.guids, group.filter, group.object_types, group.filter_name))
    return wanted


def _resolve_selected_guids(
    guids: list[str] | None,
    tree: FilterGroup | FilterCondition | None,
    object_types: list[str],
    filter_name: str | None,
) -> set[str]:
    """
    Turn the selector of `add_marks` into the set of model object GUIDs it names.

    Args:
        guids: Explicit GUIDs, None when not given. An empty list names nothing
        tree: Filter tree
        object_types: Object types the filter tree is evaluated for
        filter_name: Saved Tekla selection filter name

    Returns:
        GUIDs of the selected objects. A filter is evaluated model-wide, so the set can
        hold objects that are not in any view.

    Raises:
        ValueError: If not exactly one selector is given, or the filter is invalid.
    """
    if sum([guids is not None, tree is not None, filter_name is not None]) != 1:
        raise ValueError("Give exactly one of `guids`, `filter` or `filter_name`")
    if guids is not None:
        return {normalize_guid(guid) for guid in guids}

    model = TeklaModel()
    if tree is not None:
        expression = build_filter_expression(prepare_filter_tree(FILTER_ADAPTER.validate_python(tree)), object_types)
        matches = model.get_objects_by_filter(expression)
    else:
        assert filter_name is not None
        require_selection_filter(filter_name)
        matches = model.get_objects_by_filter(filter_name)

    selected: set[str] = set()
    while matches.MoveNext():
        selected.add(matches.Current.Identifier.GUID.ToString())
    return selected


def _create_marks(handler: TeklaDrawingHandler, model_path: str, drawing_objs: list[Any]) -> None:
    """
    Add real marks with Tekla's own "add marks" command.

    The Open API `Mark.Insert()` makes associative notes, not part marks, so the
    objects are selected and a macro runs the native command. Tekla reports no result
    per object, so the caller reads the new marks back from the view.

    Args:
        handler: Drawing handler
        model_path: Path to the open Tekla model
        drawing_objs: Drawing objects to mark, from one view of the active drawing

    Raises:
        RuntimeError: If the objects cannot be selected or the macro fails.
    """
    ensure_macro_installed(CREATE_MARKS_MACRO, category="modeling")
    # The return value is not reliable (False when the selection is unchanged), so read the selection back
    # A view that is already selected makes selecting its objects fail, so start from an empty selection
    handler.clear_drawing_selection()
    handler.select_drawing_objects(drawing_objs)
    if not handler.get_selected_drawing_objects():
        raise RuntimeError("Could not select the drawing objects.")

    result_file = get_mcp_data_dir(model_path) / "create_marks.result"
    result_file.unlink(missing_ok=True)
    try:
        if run_macro(macro_name=CREATE_MARKS_MACRO).structured_content.get("status") != "success":
            raise RuntimeError(f"Macro '{CREATE_MARKS_MACRO}' failed to start.")
        # RunMacro only starts the macro, the result exists once it has finished
        wait_for_macro(CREATE_MARKS_MACRO)
        _check_macro_result(result_file, CREATE_MARKS_MACRO)
    finally:
        result_file.unlink(missing_ok=True)


def _unit_marks(view: TeklaDrawingView, model: TeklaModel, member_to_unit: dict[str, str], unit_guids: set[str]) -> dict[tuple[str, float, float], list[tuple[Any, Any]]]:
    """
    Find the marks of a view that point at the given units, including empty ones.

    Drawing objects have no identifier, so marks are grouped by their unit and insertion
    point. Several marks can share a spot, so each key holds a list in view order.

    Args:
        view: Drawing view
        model: Tekla model
        member_to_unit: Embedded-detail member part GUID -> owning assembly GUID
        unit_guids: GUIDs of the units

    Returns:
        (unit GUID, insertion X, insertion Y) -> list of (mark drawing object, content or None when empty).
    """
    found: dict[tuple[str, float, float], list[tuple[Any, Any]]] = {}
    for obj in view.get_all_objects([Mark]) or []:
        annotation = extract_annotation_content(obj, "marks", model)
        target_guid = annotation.get("target_guid")
        if target_guid is None:
            continue
        unit = member_to_unit.get(target_guid, target_guid)
        if unit in unit_guids:
            point = obj.InsertionPoint
            found.setdefault((unit, round(point.X, 1), round(point.Y, 1)), []).append((obj, annotation.get("content")))
    return found


def _new_unit_marks(before: dict[tuple[str, float, float], list[tuple[Any, Any]]], after: dict[tuple[str, float, float], list[tuple[Any, Any]]]) -> list[tuple[str, Any, Any]]:
    """
    Compare two `_unit_marks` results and return the marks that appeared in between.

    A spot that holds more marks than before counts its extra marks as new, so a new mark
    placed on an old one is found too. The view lists new marks after the old ones.

    Args:
        before: Marks before the change
        after: Marks after the change

    Returns:
        List of (unit GUID, mark drawing object, content or None when empty).
    """
    return [(key[0], mark, content) for key, marks in after.items() for mark, content in marks[len(before.get(key, [])) :]]


def _mark_kind(element_type: str) -> str:
    """
    Tell which kind of mark an object gets: 'bolt', 'rebar' or 'part'.

    Args:
        element_type: Element type of the mark target

    Returns:
        The mark kind
    """
    if "Bolt" in element_type:
        return "bolt"
    return "rebar" if "Rebar" in element_type else "part"


def _find_mark_properties_file(name: str, kind: str) -> Path | None:
    """
    Find the mark properties file of a mark kind.

    Only a file of the kind's own mark type counts ('.pm' for parts, '.rm' then '.mrm'
    for reinforcement, '.sm' for bolts), as another type holds other mark settings.
    Folders are searched in Tekla's order: model, project, firm, then system.

    Args:
        name: Mark properties file name without extension
        kind: Mark kind from `_mark_kind`

    Returns:
        Path of the file, or None if there is none.
    """
    extensions = {"part": (".pm",), "rebar": (".rm", ".mrm"), "bolt": (".sm",)}[kind]
    folders = [(Path(TeklaModel().model_path) / "attributes", False)]
    folders += [(Path(directory), True) for option in ("XS_PROJECT", "XS_FIRM") for directory in get_advanced_option_directories(option)]
    # Tekla reads only the listed system folders, not their subfolders
    folders += [(Path(directory), False) for directory in get_advanced_option_directories("XS_SYSTEM")]
    for extension in extensions:
        for folder, recursive in folders:
            # Sorted, so a name found in several subfolders always gives the same file
            matches = sorted(folder.rglob(f"{name}{extension}")) if recursive else [folder / f"{name}{extension}"]
            found = next((path for path in matches if path.is_file()), None)
            if found:
                return found
    return None


def _load_mark_properties(model_path: str, marks: list[Any], name: str, kind: str) -> list[bool]:
    """
    Load a mark properties file onto the attributes of marks or associative notes.

    The Open API loads mark properties only from '.note' files, which hold the same
    settings as part, reinforcement and bolt mark files. The file is copied to a
    temporary '.note' file for the load, with its dialog name changed to the note's. The
    caller saves the marks with `Modify()` or `Insert()`.

    Args:
        model_path: Path to the open Tekla model
        marks: Marks or associative notes, not yet saved
        name: Mark properties file name without extension, 'standard' for Tekla's default
        kind: Mark kind from `_mark_kind`, choosing the file type

    Returns:
        Per mark, in order, whether the file loaded onto it.
    """
    source = _find_mark_properties_file(name, kind)
    if source is None:
        # Tekla's own 'standard' mark file may not be on disk, the note default stands in for it
        return [name == "standard" and bool(mark.Attributes.LoadAttributes("standard")) for mark in marks]
    temporary = Path(model_path) / "attributes" / f"mcp_{uuid.uuid4().hex[:12]}.note"
    # Older files name their dialog on every line ('pmark_dial.content_1'), which a note does not read as its own
    temporary.write_bytes(re.sub(rb"(?m)^\w+_dial\.", b"note_dial.", source.read_bytes()))
    try:
        return [bool(mark.Attributes.LoadAttributes(temporary.stem)) for mark in marks]
    finally:
        temporary.unlink(missing_ok=True)


def _insert_associative_notes(view: TeklaDrawingView, model: TeklaModel, unmarked: list[tuple[dict[str, Any], _MarkTarget]], name: str, kind: str) -> dict[str, tuple[str, str | None]]:
    """
    Add an associative note to each object that Tekla's add marks command gave no mark.

    `Mark.Insert()` works in any view but makes an associative note, not a part mark.
    A note is placed at the centre of its object. Tekla would otherwise put every note at
    the view origin, so an object with no position gets no note.

    Args:
        view: View the objects are in
        model: Tekla model
        unmarked: (result record, target) pairs, from one view
        name: Mark properties file name to load onto the notes, 'standard' for Tekla's default
        kind: Mark kind from `_mark_kind`, choosing the file type

    Returns:
        Object GUID -> (outcome, message). The outcome is 'note' for a note that shows its
        content, 'empty' for a note that shows nothing or 'failed' when no note was added.
        The message is None for a note added as wanted.
    """
    outcome: dict[str, tuple[str, str | None]] = {}
    placed: list[tuple[str, Any]] = []
    for record, target in unmarked:
        # One object failing must not stop the others or lose the commit of what was already added
        try:
            # An embedded detail gets one note, on its main part
            anchor = target.drawing_objs[0]
            model_obj = model.get_object_by_id(anchor.ModelIdentifier.ID)
            centre = None
            if model_obj is not None and hasattr(model_obj, "GetSolid"):
                with WorkPlaneScope(model):
                    solid = model_obj.GetSolid()
                    if solid is not None:
                        low, high = solid.MinimumPoint, solid.MaximumPoint
                        centre = view.to_view_coords(Point((low.X + high.X) / 2, (low.Y + high.Y) / 2, (low.Z + high.Z) / 2))
            if centre is None:
                outcome[record["guid"]] = ("failed", "Tekla's add marks command made no mark, and the object has no solid to place an associative note at")
                continue
            note = Mark(anchor)
            note.InsertionPoint = Point(centre[0], centre[1], 0)
            placed.append((record["guid"], note))
        except Exception as e:
            outcome[record["guid"]] = ("failed", f"Tekla's add marks command made no mark, and adding an associative note failed: {type(e).__name__}: {e}")
    if not placed:
        return outcome

    try:
        loaded = _load_mark_properties(model.model_path, [note for _, note in placed], name, kind)
    except Exception as e:
        logger.warning("add_marks: loading '%s' onto associative notes failed: %s", name, e)
        loaded = [False] * len(placed)
    for (guid, note), note_loaded in zip(placed, loaded):
        try:
            if not note.Insert():
                outcome[guid] = ("failed", "Tekla's add marks command made no mark, and the associative note could not be inserted either")
            elif extract_annotation_content(note, "marks", model).get("content") is None:
                outcome[guid] = ("empty", f"Added as an associative note, but the '{name}' mark properties show nothing for this object")
            elif not note_loaded:
                outcome[guid] = ("note", f"Added as an associative note, but mark properties '{name}' could not be loaded onto it")
            else:
                outcome[guid] = ("note", None)
        except Exception as e:
            outcome[guid] = ("failed", f"Tekla's add marks command made no mark, and adding an associative note failed: {type(e).__name__}: {e}")
    return outcome


# Mark properties file extensions for the objects `add_marks` marks: part, reinforcement, bolt and merged reinforcement marks
MARK_PROPERTIES_EXTENSIONS = (".pm", ".rm", ".sm", ".mrm")


def _require_mark_properties(names: set[str]) -> None:
    """
    Check that each mark properties file exists for at least one mark type.

    Tekla loads nothing for an unknown name and reports no error, so a typo would leave the
    marks as the view's mark settings make them. The same lookup is used as for the load.

    Args:
        names: Mark properties file names without extension

    Raises:
        ValueError: If a name matches no mark properties file.
    """
    missing = sorted(name for name in names if name != "standard" and not any(_find_mark_properties_file(name, kind) for kind in ("part", "rebar", "bolt")))
    if missing:
        raise ValueError(f"Mark properties file(s) not found: {missing}. Looked for {', '.join(MARK_PROPERTIES_EXTENSIONS)} files in the model, project, firm and system folders")


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def add_marks(
    groups: Annotated[
        list[MarkGroup],
        Field(
            description="Groups of objects to mark. The first group naming an object claims it",
            min_length=1,
        ),
    ],
    view_keys: Annotated[list[str] | None, Field(description="Views to mark in (from `get_drawing_views`). Omit for every non-sheet view, empty for none")] = None,
    only_unmarked: Annotated[bool, Field(description="Skip objects that already have a mark")] = True,
    add_notes_if_no_marks: Annotated[
        list[str] | None,
        Field(description="Views from `skipped_views` to add associative notes in instead. Only when the user asks"),
    ] = None,
) -> ToolResult:
    """
    Add part marks in the active drawing, with mark properties per group.

    A view without part marks in its view properties is left as it is and listed in
    `skipped_views`. Marks cannot be undone and are not arranged. The drawing selection
    is cleared.

    ### EXAMPLES
    # Reinforcement with one file, class 1 with another, the rest with the view's mark settings
    {"groups": [
        {"object_types": ["rebar"], "filter": {"field": "rebar.name", "op": "Is Equal", "value": "*"}, "mark_properties": "REBAR_MARK"},
        {"filter": {"field": "part.class", "op": "Is Equal", "value": 1}, "mark_properties": "WALL_MARK"},
        {"all": true}
    ]}
    """
    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()
    model = TeklaModel()

    wanted = _resolve_group_selectors(groups)
    _require_mark_properties({group.mark_properties for group in groups if group.mark_properties})
    # A sheet holds no model objects to mark
    views = [v for v in ([handler.get_view_by_key(key) for key in dict.fromkeys(view_keys)] if view_keys is not None else handler.get_drawing_views()) if not v.is_sheet]
    note_views = set(add_notes_if_no_marks or [])
    unknown_note_views = note_views - {v.view_key for v in views}
    if unknown_note_views:
        raise ValueError(f"`add_notes_if_no_marks` names views that are not marked in this call: {sorted(unknown_note_views)}")

    # Each object lands in one bucket per view
    # 'added_with_default_properties': marked, but the group's file did not load, or 'standard' in a note view for a group without one
    # 'added_empty': marked, but the mark shows nothing
    buckets: dict[str, list[dict[str, Any]]] = {name: [] for name in ("added", "added_with_default_properties", "added_empty", "added_as_notes", "skipped_already_marked", "failed")}
    skipped_views: list[dict[str, Any]] = []
    notes_ignored_views: list[str] = []
    matched: set[str] = set()
    unresolved_count = 0
    # Set once Tekla's add command has run, from then on the drawing is committed even if a later view fails
    touched = False
    committed = True
    try:
        for view in views:
            targets, member_to_unit, view_unresolved = _find_mark_targets(view, model)
            unresolved_count += view_unresolved
            marked = _collect_marked_units(view, model, member_to_unit)
            members: list[tuple[dict[str, Any], _MarkTarget]] = []
            for target in targets:
                # The first group naming the object claims it
                group_index = next((i for i, names in enumerate(wanted) if names is None or target.guids & names), None)
                if group_index is None:
                    continue
                matched |= target.guids & (wanted[group_index] or set())
                record = {"view_key": view.view_key, "guid": target.guid, "element_type": target.element_type, "group": group_index}
                if only_unmarked and target.guid in marked:
                    buckets["skipped_already_marked"].append(record)
                else:
                    members.append((record, target))
            if not members:
                continue

            # Tekla's add command marks an object in only one view when it is selected in several, so each view gets its own run
            # It gives no per-object result, so the marks that appeared are read back
            units = {target.guid for _, target in members}
            marks_before = _unit_marks(view, model, member_to_unit, units)
            # An object with no visible mark but a blank part mark from an earlier run reuses it, so a repeated call
            # does not pile up blank marks in a view without part marks
            new_marks: dict[str, list[tuple[Any, Any]]] = {}
            for (unit, _, _), unit_marks in marks_before.items():
                if unit not in marked:
                    new_marks.setdefault(unit, []).extend((mark, None) for mark, content in unit_marks if content is None and not mark.IsAssociativeNote)
            new_marks = {unit: unit_marks for unit, unit_marks in new_marks.items() if unit_marks}
            to_run = [(record, target) for record, target in members if target.guid not in new_marks]
            if to_run:
                try:
                    touched = True
                    _create_marks(handler, model.model_path, [obj for _, target in to_run for obj in target.drawing_objs])
                except Exception as e:
                    error = str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"
                    logger.warning("add_marks: run in view %s failed: %s", view.view_key, error)
                    buckets["failed"].extend({**record, "error": error} for record, _ in members)
                    continue
                for unit, mark, content in _new_unit_marks(marks_before, _unit_marks(view, model, member_to_unit, units)):
                    new_marks.setdefault(unit, []).append((mark, content))

            # A view where no object got a visible mark has no part marks configured. It takes an object that was not marked
            # before to tell, as Tekla may add no further mark to a marked one in any view
            no_part_marks = bool(units - marked) and not any(content is not None for unit_marks in new_marks.values() for _, content in unit_marks)
            if no_part_marks and view.view_key not in note_views:
                blank_count = sum(len(unit_marks) for unit_marks in new_marks.values())
                message = f"No visible part mark was added in view '{view.name or view.view_key}'. Part marks are not configured in its view properties, are switched off, or show nothing for these objects, so no mark properties file was loaded. If that is intentional, nothing more is needed. To add associative notes there instead, call `add_marks` again with `add_notes_if_no_marks` set to ['{view.view_key}']."
                if blank_count:
                    message += f" The view has {blank_count} blank mark(s) from Tekla's add marks command, which were not removed."
                skipped_views.append({"view_key": view.view_key, "view_name": view.name, "objects": len(members), "blank_marks_left": blank_count, "guids": sorted(units), "message": message})
                continue
            if not no_part_marks and view.view_key in note_views:
                notes_ignored_views.append(view.view_key)

            # (file name, mark kind) -> objects to load it onto, or to add a note to
            loads: dict[tuple[str, str], list[tuple[dict[str, Any], list[Any]]]] = {}
            notes: dict[tuple[str, str], list[tuple[dict[str, Any], _MarkTarget]]] = {}
            for record, target in members:
                properties = groups[record["group"]].mark_properties
                key = (properties or "standard", _mark_kind(target.element_type))
                unit_marks = new_marks.get(target.guid, [])
                if unit_marks and (properties or no_part_marks):
                    loads.setdefault(key, []).append((record, [mark for mark, _ in unit_marks]))
                elif unit_marks and any(content is not None for _, content in unit_marks):
                    buckets["added"].append(record)
                elif unit_marks:
                    buckets["added_empty"].append(
                        {**record, "error": "The mark was added with the view's mark settings, but they show nothing for this object. Give the group a `mark_properties` file"}
                    )
                elif no_part_marks:
                    notes.setdefault(key, []).append((record, target))
                elif target.guid in marked:
                    buckets["failed"].append({**record, "error": "No new mark appeared. Tekla may not add a further mark to an object that already has one in the view"})
                else:
                    buckets["failed"].append({**record, "error": "No mark appeared after the add marks command. The view's mark settings may leave out this object type"})

            for (name, kind), items in loads.items():
                all_marks = [mark for _, marks in items for mark in marks]
                try:
                    loaded = dict(zip(map(id, all_marks), _load_mark_properties(model.model_path, all_marks, name, kind)))
                except Exception as e:
                    loaded = {}
                    logger.warning("add_marks: loading '%s' in view %s failed: %s", name, view.view_key, e)
                for record, marks in items:
                    try:
                        saved = all([loaded.get(id(mark), False) and mark.Modify() for mark in marks])
                        # A mark that is not saved keeps the view's mark settings, so the content is read back from the drawing
                        for mark in marks:
                            mark.Select()
                        visible = any(extract_annotation_content(mark, "marks", model).get("content") is not None for mark in marks)
                    except Exception as e:
                        logger.warning("add_marks: saving a mark in view %s failed: %s", view.view_key, e)
                        saved = visible = False
                    if not saved:
                        bucket = "added_with_default_properties" if visible else "added_empty"
                        buckets[bucket].append({**record, "error": f"Mark properties '{name}' could not be loaded onto the mark. Check that a '{name}' file exists for this mark type"})
                    elif not visible:
                        buckets["added_empty"].append({**record, "error": f"The mark shows nothing after loading '{name}'. Check that the file is made for this mark type"})
                    elif not groups[record["group"]].mark_properties:
                        buckets["added_with_default_properties"].append({**record, "error": "Part marks are not configured in the view properties, so the mark got the 'standard' mark properties"})
                    else:
                        buckets["added"].append(record)

            for (name, kind), note_items in notes.items():
                outcomes = _insert_associative_notes(view, model, note_items, name, kind)
                for record, _ in note_items:
                    outcome, note_message = outcomes[record["guid"]]
                    bucket = {"note": "added_as_notes", "empty": "added_empty", "failed": "failed"}[outcome]
                    buckets[bucket].append({**record, "error": note_message} if note_message else record)
    finally:
        if touched:
            committed = drawing.commit_changes()

    failed = buckets["failed"]
    marked_count = sum(len(buckets[name]) for name in ("added", "added_with_default_properties", "added_empty", "added_as_notes"))
    if not marked_count and failed and not skipped_views:
        raise RuntimeError(f"No mark could be added, {len(failed)} failed. First error: {failed[0]['error']}")
    if not committed:
        raise RuntimeError("CommitChanges() failed after adding marks.")

    counts = {f"{name}_count": len(entries) for name, entries in buckets.items()}
    logger.info("add_marks: %d view(s), %d view(s) skipped, %d unresolved, %s", len(views), len(skipped_views), unresolved_count, counts)
    issues = marked_count != len(buckets["added"]) or failed or skipped_views
    result: dict[str, Any] = {
        "status": "partial" if marked_count and issues else "success" if marked_count else "warning",
        # First, so that a caller relaying the result does not drop it
        "skipped_views": skipped_views,
        "view_keys": [v.view_key for v in views],
        **counts,
        "unresolved_count": unresolved_count,
        "groups": [
            {"group": i, "mark_properties": group.mark_properties, **{f"{name}_count": sum(1 for r in entries if r["group"] == i) for name, entries in buckets.items()}}
            for i, group in enumerate(groups)
        ],
        **buckets,
    }
    if notes_ignored_views:
        result["add_notes_ignored_views"] = notes_ignored_views
        result["add_notes_ignored_message"] = "These views have part marks configured, so no associative notes were added in them"
    # A filter is model-wide, so only explicit GUIDs can be reported as missing from the views
    explicit = {normalize_guid(guid) for group in groups for guid in group.guids or []}
    if explicit:
        result["guids_not_in_views"] = sorted(explicit - matched)
    if skipped_views and not marked_count:
        result["message"] = " ".join(entry["message"] for entry in skipped_views)
    elif not marked_count:
        result["message"] = "No mark was added. Nothing selected is shown in the views, or every selected object is already marked."
    return ToolResult(structured_content=flag_empty_scope(result, view_keys, "No views given, nothing marked"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def move_view(
    view_key: Annotated[str, Field(description="View key (from `get_drawing_views`)")],
    dx: Annotated[float, Field(description="Offset in X direction (mm)")],
    dy: Annotated[float, Field(description="Offset in Y direction (mm)")],
) -> ToolResult:
    """
    Move a view by an offset in mm.
    """
    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()
    tekla_view = handler.get_view_by_key(view_key)

    if tekla_view.is_sheet:
        raise RuntimeError("Cannot move the sheet view.")

    # Add only the offset to the exact origin, rewriting the rounded origin would nudge the view
    if not tekla_view.shift(dx, dy):
        raise RuntimeError(f"Failed to move view '{view_key}'.")

    if not drawing.commit_changes():
        raise RuntimeError(f"CommitChanges() failed after moving view '{view_key}'.")

    new_x, new_y = tekla_view.origin
    return ToolResult(structured_content={"status": "success", "view_key": view_key, "new_origin_x": new_x, "new_origin_y": new_y})


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def align_section_views(
    view_keys: Annotated[list[str] | None, Field(description="Section view keys to align (from `get_drawing_views`). Omit for all section views, empty for none")] = None,
    overlap_tolerance: Annotated[
        float,
        Field(description="Overlap in mm, on the non-aligned axis, above which a section is treated as intentionally placed outside its projection lane and left as-is"),
    ] = 5.0,
) -> ToolResult:
    """
    Align section views in projection with the view they were cut from.

    A horizontal cut aligns X, a vertical cut aligns Y. The parent is the view
    holding a section mark whose name matches the section view's name.

    A section is only aligned if it sits in its projection lane: beside the
    parent for a vertical cut, above or below it for a horizontal cut.
    `overlap_tolerance` sets how much overlap on the other axis is tolerated
    before a section counts as out of its lane.
    """
    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()

    tekla_views = [v for v in handler.get_drawing_views() if not v.is_sheet]
    by_key = {v.view_key: v for v in tekla_views}

    # Frames of every view, shifted as views move, so the checks see the final layout
    frames = {tv.view_key: tv.frame_box for tv in tekla_views}
    sheet_width, sheet_height = drawing.sheet_size
    sheet = BBox(0.0, 0.0, sheet_width, sheet_height)
    # Pages of a multi-page sheet: a section is never moved onto another page
    grid = detect_sheet_grid(sheet_width, sheet_height)
    _, cols, rows = grid or (None, 1, 1)

    # Parent lookup must see every view: a section's parent may be outside view_keys
    owners = find_section_mark_owners(tekla_views)

    # Views already within this many mm of their projection are left untouched
    snap_tolerance = get_tolerance("snap_tolerance", group="drawings", default=0.1)

    target_set: set[str] | None = None
    moves: list[dict[str, Any]] = []
    already_aligned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    # An empty list selects no views: it must never widen to all of them
    if view_keys is not None:
        missing = [k for k in view_keys if k not in by_key]
        if missing:
            raise ValueError(f"View(s) not found: {missing}. Use `get_drawing_views` to list valid keys.")
        target_set = set(view_keys)
        for key in view_keys:
            if by_key[key].view_type != "SectionView":
                skipped.append({"view_key": key, "view_name": by_key[key].name, "reason": "not a section view, cannot align"})

    resolved: dict[str, tuple[str, Any]] = {}
    for v in tekla_views:
        if v.view_type != "SectionView" or (target_set is not None and v.view_key not in target_set):
            continue
        candidates = owners.get(v.view_key, [])
        if not candidates:
            skipped.append({"view_key": v.view_key, "view_name": v.name, "reason": "no matching section mark found"})
        elif len(candidates) > 1:
            names = [by_key[owner_key].name or owner_key for owner_key, _ in candidates]
            skipped.append({"view_key": v.view_key, "view_name": v.name, "reason": f"ambiguous parent: section marks named '{v.name}' in views {names}"})
        else:
            resolved[v.view_key] = candidates[0]

    def chain_length(key: str) -> int:
        """Count the sections from `key` up to the first view that does not move."""
        seen: set[str] = set()
        while key in resolved and key not in seen:
            seen.add(key)
            key = resolved[key][0]
        return len(seen)

    # A section cut from another section moves after it, at any depth, so it lines up with where the parent ends up
    for key in sorted(resolved, key=chain_length):
        v = by_key[key]
        parent_key, mark = resolved[key]
        alignment = compute_section_alignment(v, by_key[parent_key], mark)
        if alignment is None:
            skipped.append({"view_key": key, "view_name": v.name, "reason": "section mark has no endpoint geometry (LeftPoint/RightPoint)"})
            continue
        angle = math.degrees(math.atan2(abs(mark.RightPoint.Y - mark.LeftPoint.Y), abs(mark.RightPoint.X - mark.LeftPoint.X)))
        angle = min(angle, 90.0 - angle)
        if angle > 1.0:
            skipped.append({"view_key": key, "view_name": v.name, "reason": f"inclined cut ({angle:.1f} degrees), only horizontal and vertical cuts are aligned"})
            continue
        axis, delta = alignment
        if abs(delta) < snap_tolerance:
            already_aligned.append({"view_key": key, "view_name": v.name, "parent_view_key": parent_key, "axis": axis})
            continue

        # Placement classifier, not a collision check. If the section overlaps the
        # parent on the axis that does not change during alignment, it was likely
        # placed outside its normal lane on purpose. Aligning it would move it across
        # the parent, so we leave it where it is
        f, p = frames[key], frames[parent_key]
        overlap = min(f.ymax, p.ymax) - max(f.ymin, p.ymin) if axis == "x" else min(f.xmax, p.xmax) - max(f.xmin, p.xmin)
        if overlap > overlap_tolerance:
            other = "Y" if axis == "x" else "X"
            skipped.append({"view_key": key, "view_name": v.name, "reason": f"left as-is: placed outside the projection lane ({other}-overlap with parent {overlap:.1f} mm > {overlap_tolerance} mm)"})
            continue

        moved_frame = BBox(f.xmin + delta, f.ymin, f.xmax + delta, f.ymax) if axis == "x" else BBox(f.xmin, f.ymin + delta, f.xmax, f.ymax + delta)
        page_before, page_after = (assign_sheet_number(b.xmin, b.ymin, b.xmax - b.xmin, b.ymax - b.ymin, sheet_width / cols, sheet_height / rows, cols, rows) for b in (f, moved_frame))
        if grid and page_before and page_after and page_before != page_after:
            skipped.append({"view_key": key, "view_name": v.name, "reason": f"left as-is: aligning would move it from page {page_before} to page {page_after}"})
            continue

        # Collect per-view failures and keep going, rather than aborting mid-loop
        # and stranding views already moved in this pass
        try:
            ok = v.shift(delta, 0.0) if axis == "x" else v.shift(0.0, delta)
        except Exception as e:
            logger.error("Failed to align view %s: %s", key, e)
            failed.append({"view_key": key, "view_name": v.name, "reason": str(e)})
            continue
        if not ok:
            failed.append({"view_key": key, "view_name": v.name, "reason": "Modify() returned False"})
            continue
        frames[key] = moved_frame
        moves.append({"view_key": key, "view_name": v.name, "parent_view_key": parent_key, "axis": axis, "delta": round(delta, 1)})

    # Warn, but keep the move, when an aligned section lands on another view or off the sheet
    overlaps = find_box_overlaps([m["view_key"] for m in moves], frames)
    for m in moves:
        m["overlapping_views"] = [{"view_key": k, "view_name": by_key[k].name} for k in overlaps.get(m["view_key"], [])]
        m["off_sheet"] = sticks_out(frames[m["view_key"]], sheet)
    overlapping_count = sum(1 for m in moves if m["overlapping_views"])
    off_sheet_count = sum(1 for m in moves if m["off_sheet"])

    # Report the moves even when saving fails: the views were already modified
    commit_failed = bool(moves) and not drawing.commit_changes()
    if commit_failed or (failed and not moves):
        status = "error"
    elif failed:
        status = "partial"
    elif overlapping_count or off_sheet_count:
        status = "warning"
    else:
        # Nothing to align at all is worth a warning, a drawing already in order is not
        status = "success" if moves or already_aligned else "warning"
    logger.info(
        "align_section_views: aligned %d section view(s), %d already aligned, %d overlapping another view, %d off the sheet, skipped %d, failed %d",
        len(moves),
        len(already_aligned),
        overlapping_count,
        off_sheet_count,
        len(skipped),
        len(failed),
    )
    result: dict[str, Any] = {
        "status": status,
        "aligned_count": len(moves),
        "overlapping_count": overlapping_count,
        "off_sheet_count": off_sheet_count,
        "moves": moves,
        "already_aligned_count": len(already_aligned),
        "already_aligned": already_aligned,
        "skipped_count": len(skipped),
        "skipped": skipped,
        "failed_count": len(failed),
        "failed": failed,
    }
    if commit_failed:
        result["message"] = "CommitChanges() failed after aligning section views, the moves may not be saved"
    return ToolResult(structured_content=flag_empty_scope(result, view_keys, "No views given, nothing aligned"))


def _section_cut(mark: Any) -> SectionCut:
    """
    Return whether a section mark cuts vertically or horizontally in its view.

    Args:
        mark: Tekla section mark

    Returns:
        'vertical' or 'horizontal'
    """
    lp, rp = mark.LeftPoint, mark.RightPoint
    return "vertical" if abs(lp.X - rp.X) < abs(lp.Y - rp.Y) else "horizontal"


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def create_section_view(
    view_key: Annotated[str, Field(description="View to cut the section from (from `get_drawing_views`), usually the front view")],
    part_guid: Annotated[str, Field(description="Part to cut through (from `get_view_objects`, where `is_main_part` marks the main part)")],
    cut: Annotated[SectionCut, Field(description="Orientation of the cut line in the view")],
    direction: Annotated[
        SectionDirection | None,
        Field(description="Way the section arrows point: 'left' or 'right' for a vertical cut, 'up' or 'down' for a horizontal one. Defaults to 'right' for vertical and 'down' for horizontal cuts"),
    ] = None,
    anchor: Annotated[
        Literal["start", "end"],
        Field(description="Real edge of the part's solid, as projected in the view, the cut is measured from. 'start' is the edge nearer the part's start point"),
    ] = "start",
    offset: Annotated[float, Field(ge=0, description="Distance in mm from the `anchor` edge into the part")] = 0.0,
    depth: Annotated[float, Field(gt=0, description="Section depth in mm, used on both sides of the cut")] = 500.0,
    view_settings: Annotated[str, Field(description="Saved section view settings name ('.vi' file)")] = "standard",
    mark_settings: Annotated[str, Field(description="Saved section mark settings name ('.cs' file)")] = "standard",
) -> ToolResult:
    """
    Create a section view through a part, cut `offset` from its real start or end edge.

    The new view is placed next to the view's other sections of the same orientation, or beside the view.
    """
    look = resolve_section_direction(cut, direction)

    # Tekla loads blank defaults for an unknown settings name, so check the names first
    for name, extension in ((view_settings, ".vi"), (mark_settings, ".cs")):
        require_attribute_file(name, extension, f"Settings file ({extension})")

    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()
    parent = handler.get_view_by_key(view_key)
    if parent.is_sheet:
        raise ValueError("Cannot cut a section from the sheet. Use a model view from `get_drawing_views`.")
    if parent.view_type == "_3DView":
        raise ValueError("Cannot cut a section from a 3D view. Use a front, top, end or section view.")

    model = TeklaModel()
    part = model.get_object_by_guid(part_guid)
    if part is None:
        raise ValueError(f"Part '{part_guid}' not found in the model")
    wrapped = wrap_model_object(part)
    if not isinstance(wrapped, TeklaPart):
        raise ValueError(f"'{part_guid}' is a {type(part).__name__}, not a part")

    # Outline of the real solid, with cuts, as seen in the view. The solid's box is exact and
    # cheap when the part's axes follow the view's. A rotated part needs every vertex
    view_cs = parent.view.ViewCoordinateSystem
    with WorkPlaneScope(model) as work_plane_handler:
        # The part was read in the user's work plane and its points do not follow a plane change, so read it again
        part.Select()
        ends = (Point(part.StartPoint), Point(part.EndPoint)) if isinstance(wrapped, TeklaBeam) else None
        box = get_oriented_box(wrapped, work_plane_handler)
        if box is None:
            raise ValueError(f"Part '{part_guid}' has no solid")
        if box.aligned_with((view_cs.AxisX.X, view_cs.AxisX.Y, view_cs.AxisX.Z), (view_cs.AxisY.X, view_cs.AxisY.Y, view_cs.AxisY.Z)):
            points = [Point(float(c[0]), float(c[1]), float(c[2])) for c in box.corners()]
        else:
            points = get_solid_vertices(wrapped)
    if not parent.shows(points):
        raise ValueError(f"Part '{part_guid}' is outside view '{view_key}'. Pick a part from `get_view_objects` of that view.")
    extent = BBox.from_points([parent.to_view_coords(p) for p in points])
    start, end = (parent.to_view_coords(ends[0]), parent.to_view_coords(ends[1])) if ends else (None, None)
    cut_at, note = section_cut_at(start, end, extent, look, anchor, offset)

    # A view can crop a long part. The edge must be visible and the line stays inside the view
    shown = parent.restriction_box
    if not shown.contains_point(*cut_at):
        raise ValueError(f"The {anchor} edge of part '{part_guid}' is outside view '{view_key}', the view shows only part of it")
    visible = extent.intersection(shown) or extent
    left, right = section_cut_points(cut_at, look, visible, SECTION_MARK_OVERHANG * parent.scale)

    # Sections already cut from this view with the same orientation, the group the new one joins
    # The sheet lists the marks of every view, so it must not take part in the parent lookup
    views = [v for v in handler.get_drawing_views() if not v.is_sheet]
    parents = detect_section_parents(views)
    group = [v.frame_box for v in views if v.view_key in parents and parents[v.view_key][0] == view_key and _section_cut(parents[v.view_key][1]) == cut]

    section, mark = parent.create_section(left, right, depth, depth, view_settings, mark_settings)
    try:
        moved = _place_section(handler, section, mark, parent, group, cut, look)
        if not drawing.commit_changes():
            raise RuntimeError("CommitChanges() failed after creating the section view.")
    except Exception:
        # Leave no half-placed section behind, a retry would make a second one
        _remove_section(section, mark)
        drawing.commit_changes()
        raise

    section_key = section.view_key
    frame = section.frame_box
    overlaps = [v.view_key for v in handler.get_drawing_views() if not v.is_sheet and v.view_key != section_key and v.frame_box.overlaps(frame)]
    sheet_width, sheet_height = drawing.sheet_size
    warnings = [note] if note else []
    if not moved:
        warnings.append("Could not move the section view into place, move it with `move_view`")
    if overlaps:
        warnings.append(f"The section view overlaps views {overlaps}")
    if sticks_out(frame, BBox(0.0, 0.0, sheet_width, sheet_height)):
        warnings.append(f"The section view sticks out of the {sheet_width:g} x {sheet_height:g} mm sheet, move it with `move_view`")
    logger.info("create_section_view: section '%s' cut from view '%s' through part %s", section.name, view_key, part_guid)
    return ToolResult(
        structured_content={
            "status": "warning" if warnings else "success",
            "section_view_key": section_key,
            "section_name": section.name,
            "parent_view_key": view_key,
            "part": _describe_model_object(part_guid, part),
            "cut": cut,
            "direction": look,
            "anchor": anchor,
            "offset": offset,
            "depth": depth,
            "view_settings": view_settings,
            "mark_settings": mark_settings,
            "mark_points_in_view": {"left": [round(c, 1) for c in left], "right": [round(c, 1) for c in right]},
            "frame_on_sheet": [round(c, 1) for c in frame],
            "warnings": warnings,
        }
    )


def _place_section(handler: TeklaDrawingHandler, section: TeklaDrawingView, mark: Any, parent: TeklaDrawingView, group: list[BBox], cut: SectionCut, look: SectionDirection) -> bool:
    """
    Move a new section view next to its group, or beside its parent when it has none.

    Tekla puts the new view at the parent's origin. Views in the way push it further out.

    Args:
        handler: Drawing handler of the active drawing
        section: The new section view
        mark: Its section mark in the parent view
        parent: View the section was cut from
        group: Sheet boxes of the parent's other sections with the same orientation
        cut: Orientation of the cut
        look: Way the section arrows point

    Returns:
        True if every move was accepted
    """
    if group:
        (dx, dy), side = join_section_group(section.frame_box, group, parent.frame_box, cut, SECTION_VIEW_GAP)
    else:
        dx, dy = beside_offset(parent.frame_box, section.frame_box, look, SECTION_VIEW_GAP)
        side = look
    ox, oy = section.view.Origin.X, section.view.Origin.Y
    section.origin = (ox + dx, oy + dy)
    # A column of horizontal sections is left-aligned with the group, not in projection
    alignment = compute_section_alignment(section, parent, mark) if not group or cut == "vertical" else None
    if alignment is not None:
        axis, delta = alignment
        ox, oy = section.view.Origin.X, section.view.Origin.Y
        section.origin = (ox + delta, oy) if axis == "x" else (ox, oy + delta)
    # The frame box follows the origin only after Modify()
    moved = section.modify()

    others = [v.frame_box for v in handler.get_drawing_views() if not v.is_sheet and v.view_key not in (section.view_key, parent.view_key)]
    dx, dy = push_clear(section.frame_box, others, side, SECTION_VIEW_GAP)
    if dx or dy:
        ox, oy = section.view.Origin.X, section.view.Origin.Y
        section.origin = (ox + dx, oy + dy)
        moved = section.modify() and moved
    return moved


def _remove_section(section: TeklaDrawingView, mark: Any) -> None:
    """
    Delete a section view and its mark, ignoring parts that are already gone.

    Args:
        section: Section view to delete
        mark: Its section mark
    """
    for remove in (section.delete, mark.Delete):
        try:
            remove()
        except Exception as e:
            logger.warning("create_section_view: cleanup failed: %s", e)


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def set_views_attributes(
    views_attributes: Annotated[list[ViewAttributes], Field(description="Per-view display attribute updates to apply")],
) -> ToolResult:
    """
    Set display attributes (scale, opening symbols, reflected/undeformed/unfolded) on one or more drawing views.

    Each item must set at least one attribute. Unset attributes on an item are left unchanged.

    ## EXAMPLES
    # Set the scale of a view to 1:20:
        {"views_attributes": [{"view_key": "FrontView_42", "scale": 20}]}

    # Show opening and recess symbols on a view:
        {"views_attributes": [{"view_key": "FrontView_42", "show_part_openings_or_recess_symbol": true}]}
    """
    if not views_attributes:
        raise ValueError("views_attributes is required")

    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()
    index = handler.index_views_by_key()

    results: list[dict[str, Any]] = []
    succeeded = 0
    partial = 0
    applied = 0

    for item in views_attributes:
        tekla_view = index.get(item.view_key)
        if tekla_view is None:
            results.append({"view_key": item.view_key, "status": "failed", "message": "View not found"})
            continue
        if tekla_view.is_sheet:
            results.append({"view_key": item.view_key, "status": "failed", "message": "Cannot set attributes on the sheet view"})
            continue
        updated = item.model_dump(exclude={"view_key"}, exclude_none=True)
        try:
            if not tekla_view.set_attributes(**updated):
                results.append({"view_key": item.view_key, "status": "failed", "message": "set_attributes() returned False"})
                continue

            applied += 1
            actual = tekla_view.display_settings
            mismatches = {k: {"requested": v, "actual": actual[k]} for k, v in updated.items() if k in actual and actual[k] != v}
            if mismatches:
                partial += 1
                logger.warning("View '%s': set_attributes applied but Tekla ignored: %s", item.view_key, mismatches)
                results.append({"view_key": item.view_key, "status": "partial", "updated": updated, "warning": f"Tekla did not apply attributes: {mismatches}"})
            else:
                succeeded += 1
                results.append({"view_key": item.view_key, "status": "success", "updated": updated})
        except Exception as e:
            logger.error("Failed to set attributes on view %s: %s", item.view_key, e)
            results.append({"view_key": item.view_key, "status": "error", "message": str(e)})

    total = len(views_attributes)
    status = "success" if succeeded == total else "partial" if succeeded or partial else "error"
    logger.info("set_views_attributes: %d/%d updated, %d partial", succeeded, total, partial)

    if applied > 0 and not drawing.commit_changes():
        raise RuntimeError("CommitChanges() failed after setting view attributes.")

    return ToolResult(
        structured_content={
            "status": status,
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results,
        }
    )


# Drawing types behind each `object_types` value of `delete_drawing_objects`. View marks (section,
# detail) are left out on purpose, they belong to their view and are not annotations to clean up
_VIEW_MARK_TYPES = (SectionMark, CurvedSectionMark, DetailMark)
_DELETABLE_TYPES: dict[str, tuple[type, ...]] = {
    # Tekla has two unrelated cloud classes, a hand-drawn rectangular cloud is not a `Cloud`
    "check_clouds": (Cloud, RectangularCloud),
    "revision_clouds": (Cloud, RectangularCloud),
    "graphics": tuple(t for t in CATEGORY_TYPES["graphics"] if t not in (Cloud, RectangularCloud)),
    "marks": tuple(t for t in CATEGORY_TYPES["marks"] if t not in _VIEW_MARK_TYPES and t is not LevelMark),
    "level_marks": (LevelMark,),
    "dimensions": CATEGORY_TYPES["dimensions"],
    "text": CATEGORY_TYPES["text"],
}


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def delete_drawing_objects(
    object_types: Annotated[
        list[Literal["check_clouds", "revision_clouds", "dimensions", "marks", "level_marks", "text", "graphics"]],
        Field(
            description="Object kinds to consider, empty for none. 'check_clouds' are the clouds drawn by the drawing checks of this server, 'revision_clouds' are all other clouds, including hand-made ones and check clouds drawn before they were tagged. 'graphics' means lines and shapes without clouds. 'level_marks' are separate from 'marks' and have no criteria. Section and detail marks are never deleted"
        ),
    ],
    view_keys: Annotated[
        list[str] | None,
        Field(
            description="View keys to clean (from `get_drawing_views`). Omit for all views including the sheet view, empty for none. The sheet view covers only the objects placed on the sheet itself, not those of its views"
        ),
    ] = None,
    content_filter: Annotated[
        dict[str, Any] | StringFilterOption | None,
        Field(
            description="Keep only `text` and `marks` whose displayed text matches (as in `get_view_annotations`), e.g. {'conditions': {'match_type': 'Contains', 'value': 'TBC'}}. Only valid when `object_types` has no other kind. Objects without readable text, such as level marks and weld marks, never match"
        ),
    ] = None,
    target_guids: Annotated[
        list[str] | None,
        Field(description="Keep only `marks` pointing at one of these model object GUIDs (e.g. from `get_elements_properties`). Marks whose target cannot be resolved never match. Empty for none"),
    ] = None,
    confirm_all: Annotated[bool, Field(description="Required when the criteria match every object of the chosen kinds (more than one), which includes giving no criterion")] = False,
    max_listed: Annotated[int, Field(description="Max deleted objects listed in the result. This does not limit the deletion, every matching object is deleted", ge=1)] = 200,
) -> ToolResult:
    """
    Delete drawing objects that match all the given criteria.

    There is no preview and no undo, so read the objects first with `get_view_annotations`. After a real mark
    is deleted, Tekla's marking command cannot mark that part again until the drawing is reopened.
    """
    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()

    content_filter = to_filter_option(content_filter, StringFilterOption)
    guids = {normalize_guid(g) for g in target_guids} if target_guids is not None else None

    # A criterion is only meaningful for the kinds that carry the data it tests
    for name, given, supported in (("content_filter", content_filter is not None, ("text", "marks")), ("target_guids", guids is not None, ("marks",))):
        unsupported = [t for t in object_types if given and t not in supported]
        if unsupported:
            raise ValueError(f"`{name}` only applies to {list(supported)}. Remove {unsupported} from `object_types` or drop the criterion.")

    index = handler.index_views_by_key()
    keys = list(index) if view_keys is None else view_keys
    missing = [k for k in keys if k not in index]
    if missing:
        raise ValueError(f"View(s) not found: {missing}. Use `get_drawing_views` to list valid keys.")

    model = TeklaModel()
    matches: list[tuple[str, str, Any, dict[str, Any]]] = []
    unresolved_targets = 0
    scanned = 0
    for view_key in dict.fromkeys(keys):
        view = index[view_key]
        for category in dict.fromkeys(object_types):
            objects = view.get_all_objects(list(_DELETABLE_TYPES[category]))
            if objects is None:
                raise RuntimeError(f"Failed to enumerate objects in view '{view_key}'. The view state may be corrupted or the connection lost.")
            for obj in objects:
                # The sheet view also lists the objects of its views, those are deleted through their own view
                if view.is_sheet and not obj.GetView().IsSheet:
                    continue
                # A dimension set owns its dimensions, deleting the set removes them too
                if isinstance(obj, StraightDimension) and obj.GetDimensionSet() is not None:
                    continue
                # Both cloud kinds are the same Tekla type, only the tag tells them apart
                if category in ("check_clouds", "revision_clouds") and is_check_cloud(obj) != (category == "check_clouds"):
                    continue
                scanned += 1
                info: dict[str, Any] = {"type": type(obj).__name__, "category": category}
                if category in ("text", "marks"):
                    # Resolving a mark target is a model lookup, only needed to filter on it or to list the object in the result
                    needs_target = guids is not None or len(matches) < max_listed
                    info = extract_annotation_content(obj, category, model if needs_target else None)
                if content_filter is not None:
                    # No text, or the "N/A" placeholder of level and weld marks, so a negative match must not pick it up
                    text = info.get("content")
                    if not text or text == "N/A" or not matches_string_filter(text, content_filter):
                        continue
                if guids is not None:
                    target = info.get("target_guid")
                    if target is None:
                        unresolved_targets += 1
                        continue
                    if normalize_guid(target) not in guids:
                        continue
                matches.append((view_key, category, obj, info))

    # Without a real criterion, or with one that selects everything, a wrong call would empty the views
    if len(matches) > 1 and len(matches) == scanned and not confirm_all:
        raise ValueError(f"The criteria match all {scanned} object(s) of the chosen kinds, nothing was deleted. Pass `confirm_all` to proceed.")

    counts_by_type: dict[str, int] = {}
    for _, kind, _, _ in matches:
        counts_by_type[kind] = counts_by_type.get(kind, 0) + 1

    deleted = 0
    failed = 0
    for view_key, _, obj, _ in matches:
        try:
            if obj.Delete():
                deleted += 1
            else:
                logger.warning("Delete() returned False for %s in view '%s'", type(obj).__name__, view_key)
                failed += 1
        except Exception as e:
            logger.warning("Delete() raised for %s in view '%s': %s", type(obj).__name__, view_key, e)
            failed += 1
    if deleted > 0 and not drawing.commit_changes():
        raise RuntimeError(f"CommitChanges() failed after deleting {deleted} object(s). The drawing editor may not reflect the changes.")

    status = "success" if failed == 0 else "partial" if deleted else "error"
    logger.info(
        "delete_drawing_objects: views=%s types=%s content_filter=%s target_guids=%s matched=%d deleted=%d failed=%d",
        keys,
        object_types,
        content_filter,
        None if guids is None else len(guids),
        len(matches),
        deleted,
        failed,
    )
    result: dict[str, Any] = {
        "status": status,
        "matched_count": len(matches),
        "deleted_count": deleted,
        "failed_count": failed,
        "counts_by_type": counts_by_type,
        "returned_count": min(len(matches), max_listed),
        "objects": [{"view_key": view_key, **info} for view_key, _, _, info in matches[:max_listed]],
        "max_listed": max_listed,
        "has_more": len(matches) > max_listed,
    }
    if guids is not None:
        result["unresolved_targets"] = unresolved_targets
    flag_empty_scope(result, view_keys, "No views given, nothing deleted")
    flag_empty_scope(result, target_guids, "No GUIDs given, nothing deleted")
    return ToolResult(structured_content=flag_empty_scope(result, object_types, "No object types given, nothing deleted"))


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def delete_views(
    view_keys: Annotated[list[str], Field(description="View keys to delete (from `get_drawing_views`)")],
) -> ToolResult:
    """
    Delete one or more views from the active drawing.
    """
    if not view_keys:
        raise ValueError("view_keys is required")

    handler = TeklaDrawingHandler()
    drawing = handler.require_active_drawing()

    # Resolve all views up front in a single scan, then delete from the resolved
    # handles - avoids deleting while iterating the sheet's view enumerator.
    index = handler.index_views_by_key()

    results: list[dict[str, Any]] = []
    succeeded = 0

    # A repeated key would hit an already-deleted view and be reported as a failure
    unique_keys = list(dict.fromkeys(view_keys))
    for view_key in unique_keys:
        tekla_view = index.get(view_key)
        if tekla_view is None:
            results.append({"view_key": view_key, "status": "failed", "message": "View not found"})
            continue
        if tekla_view.is_sheet:
            results.append({"view_key": view_key, "status": "failed", "message": "Cannot delete the sheet view"})
            continue
        try:
            if tekla_view.delete():
                succeeded += 1
                results.append({"view_key": view_key, "status": "success"})
            else:
                results.append({"view_key": view_key, "status": "failed", "message": "Delete() returned False"})
        except Exception as e:
            logger.error("Failed to delete view %s: %s", view_key, e)
            results.append({"view_key": view_key, "status": "error", "message": str(e)})

    total = len(unique_keys)
    status = "success" if succeeded == total else "partial" if succeeded else "error"
    logger.info("delete_views: %d/%d deleted", succeeded, total)

    if succeeded > 0 and not drawing.commit_changes():
        raise RuntimeError("CommitChanges() failed after deleting views.")

    return ToolResult(
        structured_content={
            "status": status,
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "results": results,
        }
    )


def _export_one_drawing_to_dxf(model_path: str, plotfiles_dir: Path, mark: str) -> Path:
    """
    Export a single drawing to DXF and return its output path.

    Output names cannot be forced to contain the mark - matching by filename is
    not reliable. Instead this exports one mark per macro call and identifies its
    file by snapshotting Plotfiles/ before and after, so the single new file is
    unambiguously this mark's DXF.

    Args:
        model_path: Open model path
        plotfiles_dir: Model Plotfiles directory
        mark: Drawing mark

    Returns:
        Exported DXF path

    Raises:
        RuntimeError: If zero or more than one new DXF appears within the
            configured timeout (`get_export_timeout`, default 120s).
    """
    before = set(plotfiles_dir.glob("TEKLA_MCP_*.dxf")) if plotfiles_dir.is_dir() else set()
    timeout = get_export_timeout()

    def _poll() -> Path:
        """
        Wait for the single new DXF of this mark.

        Returns:
            New DXF path

        Raises:
            RuntimeError: If not exactly one new DXF appears
        """
        produced = _wait_for_new_files(plotfiles_dir, "TEKLA_MCP_*.dxf", before, 1, timeout, wait_message=f"Waiting for DXF to appear in Plotfiles/ for mark '{mark}'...")
        if not produced:
            raise RuntimeError(f"No DXF appeared in Plotfiles/ after {timeout:g}s for mark '{mark}'. Check the {COLLISION_EXPORT_SETTING} export setting output directory.")
        if len(produced) > 1:
            raise RuntimeError(f"Expected exactly one new DXF for mark '{mark}', found {len(produced)}: {sorted(p.name for p in produced)}")
        return produced[0]

    return _run_export_macro(model_path, COLLISION_EXPORT_SETTING, [mark], _poll)


def _export_drawings_to_dxf(
    model_path: str,
    plotfiles_dir: Path,
    expected_marks: list[str],
) -> dict[str, Path]:
    """
    Export drawings to DXF and return the resulting file paths keyed by mark.

    Exports each mark with its own macro call (see `_export_one_drawing_to_dxf`)
    rather than batching, since output filenames cannot be tied to a mark.

    Args:
        model_path: Path to the open Tekla model.
        plotfiles_dir: The model's Plotfiles/ directory.
        expected_marks: Marks of all drawings being exported.

    Returns:
        DXF paths by mark

    Raises:
        RuntimeError: If any mark's export does not produce exactly one new
            DXF within the configured timeout.
    """
    ensure_export_settings_installed(f"{COLLISION_EXPORT_SETTING}{DWGSETTING_EXTENSION}")

    # Remove any stale DXF files from previous exports
    if plotfiles_dir.is_dir():
        for p in plotfiles_dir.glob("TEKLA_MCP_*.dxf"):
            p.unlink()

    return {mark: _export_one_drawing_to_dxf(model_path, plotfiles_dir, mark) for mark in expected_marks}


def _run_dxf_drawing_check(
    marks: list[str] | None,
    busy_message: str,
    log_prefix: str,
    process: Callable[[TeklaDrawingHandler, TeklaDrawing, Path], dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Shared scaffolding for the DXF-export drawing checks.

    Guards that no drawing is open, resolves the selected drawings, enforces
    up-to-date status, and exports each to DXF. Then for every drawing it
    re-checks the drawing is still current (the export can take up to the
    export timeout), opens it, runs `process`, and closes it saving. Exported
    DXFs are always cleaned up, even if a drawing raises.

    Args:
        marks: Drawing marks to check, or None to use the Document Manager selection.
        busy_message: Error raised when a drawing is already open.
        log_prefix: Tool name used in log lines and failure records.
        process: Per-drawing callback given the handler, the active drawing and
            its DXF path. Returns that drawing's result dict with a "success"
            status. Any exception raised by it is recorded as a per-drawing error.

    Returns:
        One result dict per selected drawing, in selection order.

    Raises:
        RuntimeError: If a drawing is already open.
        ValueError: If no drawings are selected or any is out of date.
    """
    handler = TeklaDrawingHandler()

    if handler.get_active_drawing() is not None:
        raise RuntimeError(busy_message)

    model_path = TeklaModel().model_path
    plotfiles_dir = Path(model_path) / "Plotfiles"

    selected = handler.get_drawings_by_marks(marks)
    if not selected:
        # An empty `marks` checks nothing, so skip the DXF export entirely
        return []

    drawing_count = len(selected)
    expected_marks = [d.mark for d in selected]

    outdated = [d.mark for d in selected if d.up_to_date_status != "DrawingIsUpToDate"]
    if outdated:
        details = {d.mark: d.up_to_date_status for d in selected if d.up_to_date_status != "DrawingIsUpToDate"}
        raise ValueError(f"The following drawing(s) must be updated first: {outdated}. Status: {details}")

    logger.info("%s: exporting %d drawing(s) to DXF...", log_prefix, drawing_count)
    dxf_paths_by_mark = _export_drawings_to_dxf(model_path, plotfiles_dir, expected_marks)

    per_drawing_results: list[dict[str, Any]] = []

    def _fail(mark: str, message: str) -> None:
        """
        Record and log a per-drawing error.

        Args:
            mark: Drawing mark
            message: Error message
        """
        per_drawing_results.append({"mark": mark, "status": "error", "message": message})
        logger.warning("%s: %s", log_prefix, message)

    # The whole loop is wrapped in try/finally so the exported DXFs are always
    # cleaned up below, even if a drawing's processing raises
    try:
        for i, drawing in enumerate(selected, 1):
            mark = drawing.mark
            logger.info("[%d/%d] Processing '%s'...", i, drawing_count, mark)
            dxf_path = dxf_paths_by_mark.get(mark)
            if dxf_path is None or not dxf_path.exists():
                _fail(mark, f"No matching DXF for mark '{mark}'.")
                continue

            # The up-to-date status was checked before exporting, but the export
            # itself can take up to the export timeout - re-fetch and re-check
            # now, right before using the DXF, in case another process modified it
            try:
                drawing = handler.get_drawings_by_marks([mark])[0]
            except ValueError:
                _fail(mark, f"Drawing '{mark}' no longer found.")
                continue
            if drawing.up_to_date_status != "DrawingIsUpToDate":
                _fail(mark, f"Drawing '{mark}' became out of date during export (status: {drawing.up_to_date_status}).")
                continue
            if not handler.set_active_drawing(drawing):
                _fail(mark, f"Failed to open drawing '{mark}'.")
                continue

            try:
                per_drawing_results.append(process(handler, drawing, dxf_path))
            except Exception as e:
                _fail(mark, f"Error processing drawing '{mark}': {e}")
                logger.error("%s: error processing '%s': %s", log_prefix, mark, e)
            finally:
                handler.close_active_drawing(save=True)
    finally:
        # Clean up exported DXFs
        for p in dxf_paths_by_mark.values():
            try:
                p.unlink()
                logger.debug("Deleted DXF: %s", p)
            except Exception as e:
                logger.warning("Failed to delete DXF '%s': %s", p, e)

    return per_drawing_results


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def check_drawing_collisions(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to check. Omit for the drawings selected in the Document Manager, empty for none")] = None,
) -> ToolResult:
    """
    Detect mark collisions in selected drawings by exporting to DXF and analysing geometry overlaps.

    Select drawings in the Document Manager first or pass the `marks` parameter.
    A revision cloud is drawn at every found collision, colored by category: Red for
    geometry/view-frame collisions, Blue for mark overlaps, Cyan for views outside the
    sheet grid and content outside the sheet.
    """
    all_issues: list = []
    total_clouds_drawn = 0
    total_cloud_failures = 0

    # Per drawing: read its DXF, run collision checks, draw a colored revision
    # cloud per issue in the sheet view, then commit
    def _process(handler: TeklaDrawingHandler, drawing: TeklaDrawing, dxf_path: Path) -> dict[str, Any]:
        """
        Check one drawing DXF for collisions.

        Args:
            handler: Drawing handler
            drawing: Drawing to check
            dxf_path: Exported DXF path

        Returns:
            Per-drawing result
        """
        nonlocal total_clouds_drawn, total_cloud_failures
        mark = drawing.mark
        # Read the DXF, flatten block inserts to sheet coordinates
        doc = ezdxf.readfile(str(dxf_path))
        msp = doc.modelspace()

        # Get Tekla view metadata (frame positions, sheet placement) once - both
        # dict views (for checks) and raw views (to find the sheet view object)
        # come from this single API call
        tekla_views, views, _sheet_count = _resolve_drawing_views(handler, drawing)

        # Flatten view blocks into world-space sheet coordinates
        entities = resolve_entities(doc, msp)
        # Normalize export origin to sheet coordinates
        align_entities_to_sheet(entities)
        logger.info("Running collision checks for '%s' (%d entities)...", mark, len(entities))
        # Run all checks and merge nearby duplicates
        issues = run_collision_checks(views, entities)

        # Use the sheet view so DXF coordinates map directly
        sheet_view = next((v for v in tekla_views if v.is_sheet), None)

        # Draw a colored revision cloud for each issue bbox
        cloud_count = 0
        cloud_failures = 0
        for issue in issues:
            if sheet_view is None:
                cloud_failures += 1
                continue
            if draw_cloud_bbox(sheet_view.view, issue.bbox, margin=issue.margin, color=color_for_issue_types(issue.types)):
                cloud_count += 1
            else:
                cloud_failures += 1

        if cloud_count > 0 and not drawing.commit_changes():
            cloud_failures += cloud_count
            cloud_count = 0

        total_clouds_drawn += cloud_count
        total_cloud_failures += cloud_failures
        all_issues.extend(issues)
        logger.info("check_drawing_collisions: '%s' - %d issue(s), %d cloud(s)", mark, len(issues), cloud_count)
        return {
            "mark": mark,
            "status": "success",
            "issues": len(issues),
            "clouds_drawn": cloud_count,
            "cloud_failures": cloud_failures,
        }

    per_drawing_results = _run_dxf_drawing_check(
        marks,
        busy_message="A drawing is currently open. Close it first with `close_drawing` before running collision checks.",
        log_prefix="check_drawing_collisions",
        process=_process,
    )

    # Group issues by category for the report. A merged issue can have
    # multiple check types (e.g. collides_with_sheet + marks_text_overlap)
    # - counted under each type, not one composite key
    issues_by_category: dict[str, list[dict[str, Any]]] = {}
    for issue in all_issues:
        entry = {
            "bbox": [round(c, 1) for c in issue.bbox],
            "views": sorted(issue.views),
            "label": issue.label,
        }
        for cat in issue.types:
            issues_by_category.setdefault(cat, []).append(entry)

    drawing_count = len(per_drawing_results)
    succeeded_count = sum(1 for r in per_drawing_results if r["status"] == "success")
    failed_count = drawing_count - succeeded_count

    status = "success" if failed_count == 0 else "error" if succeeded_count == 0 else "partial"
    result: dict[str, Any] = {
        "status": status,
        "drawings_selected": drawing_count,
        "drawings_succeeded": succeeded_count,
        "drawings_failed": failed_count,
        "total_issues": len(all_issues),
        "issues_by_category": issues_by_category,
        "clouds_drawn": total_clouds_drawn,
        "cloud_failures": total_cloud_failures,
        "per_drawing": per_drawing_results,
    }

    logger.info("check_drawing_collisions: %d/%d drawings, %d total issues", succeeded_count, drawing_count, len(all_issues))
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing checked"))


def _dimension_lost_all_anchors(dim: Any) -> bool | None:
    """
    Whether a drawing dimension has no model objects left to anchor to.

    `GetRelatedObjects()` returns the dimension's associated model objects.
    When all anchors were deleted, the list is empty - the dimension is
    dangling even if its points happen to sit on other drawn geometry.
    A non-empty list must never rescue a geometrically unattached point,
    since Tekla keeps associativity for dimensions pointing at nothing.

    Callers treat None as fail-open (fall back to the geometric test) but
    should count it as a degraded check so a dangling dimension whose
    enumeration throws is not silently reported as fine.

    Args:
        dim: Drawing dimension

    Returns:
        True if all anchors are gone, False if one remains, None on API error
    """
    try:
        enum = dim.GetRelatedObjects()
        while enum.MoveNext():
            if isinstance(enum.Current, DrawingModelObject):
                return False
        return True
    except Exception as e:
        logger.warning("GetRelatedObjects failed for dimension, treating as anchored: %s", e)
        return None


def _collect_unattached_dimension_points(handler: TeklaDrawingHandler, targets: AttachTargets) -> tuple[int, list[dict[str, Any]], int]:
    """
    Find dimension points in the active drawing not attached to valid geometry.

    Reads each StraightDimension's StartPoint/EndPoint from non-sheet views,
    transforms to sheet coordinates, and tests against DXF attach targets.
    Views with part shortening collapse the cut-out intervals per axis
    (see `shortened_axis_to_sheet`). A dimension that lost all model anchors
    is flagged at both endpoints regardless of geometry
    (see `_dimension_lost_all_anchors`). Points at the same sheet location
    are deduplicated so each gets one cloud.

    Args:
        handler: Drawing handler with the target drawing active.
        targets: `AttachTargets` from the DXF.

    Returns:
        Tuple of (points checked, unattached point dicts, degraded dimension
        count). Each unattached dict has sheet `x`/`y` and the source `view`.
        `degraded` counts dimensions whose anchor state could not be read, so
        the caller can surface that the check was not fully conclusive.
    """
    tol = get_tolerance("dimension_snap", default=0.5, group="drawings")
    checked = 0
    degraded = 0
    unattached: dict[tuple[int, int], dict[str, Any]] = {}
    for view in handler.get_drawing_views():
        if view.is_sheet:
            continue
        dims = view.get_all_objects([StraightDimension, StraightDimensionSet])
        if not dims:
            continue
        origin_x, origin_y = view.origin
        scale = view.scale
        boxes, gap_offset = view.get_shortening()
        x_gaps, y_gaps = shortening_gaps_from_boxes(boxes)
        # GetAllObjects returns both the set and its contained dimensions,
        # so the same dimension can be seen twice. Dedup by sheet endpoints
        seen_pairs: set[tuple[tuple[int, int], tuple[int, int]]] = set()
        for d in dims:
            pairs: list[tuple[Any, Any, Any]] = []
            if isinstance(d, StraightDimensionSet):
                enum = d.GetObjects()
                while enum.MoveNext():
                    sd = enum.Current
                    pairs.append((sd.StartPoint, sd.EndPoint, sd))
            else:
                pairs.append((d.StartPoint, d.EndPoint, d))
            for sp, ep, dim in pairs:
                if sp is None or ep is None:
                    continue
                sx_sp = shortened_axis_to_sheet(sp.X, origin_x, scale, x_gaps, gap_offset)
                sy_sp = shortened_axis_to_sheet(sp.Y, origin_y, scale, y_gaps, gap_offset)
                sx_ep = shortened_axis_to_sheet(ep.X, origin_x, scale, x_gaps, gap_offset)
                sy_ep = shortened_axis_to_sheet(ep.Y, origin_y, scale, y_gaps, gap_offset)
                # Round to tolerance grid so nearby duplicate points are treated
                # as the same (removes chain endpoints and repeats)
                end_a, end_b = (round(sx_sp / tol), round(sy_sp / tol)), (round(sx_ep / tol), round(sy_ep / tol))
                pair_key = (end_a, end_b) if end_a <= end_b else (end_b, end_a)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                dim_is_vertical = abs(sx_sp - sx_ep) < abs(sy_sp - sy_ep)
                # A dimension with no model anchors left dangles at both ends.
                # None means the anchor state was unreadable - fail open to the
                # geometric test but count it as a degraded check
                anchor_state = _dimension_lost_all_anchors(dim)
                if anchor_state is None:
                    degraded += 1
                dangling_dim = anchor_state is True
                for sx, sy in ((sx_sp, sy_sp), (sx_ep, sy_ep)):
                    checked += 1
                    if not dangling_dim and dimension_point_is_attached(sx, sy, targets, tol, dim_is_vertical):
                        continue
                    key = (round(sx / tol), round(sy / tol))
                    unattached.setdefault(key, {"x": round(sx, 1), "y": round(sy, 1), "view": view.view_key})
    return checked, list(unattached.values()), degraded


@drawings_provider.tool(tags={"drawings"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def check_for_unattached_dimensions(
    marks: Annotated[list[str] | None, Field(description="Drawing marks to check. Omit for the drawings selected in the Document Manager, empty for none")] = None,
) -> ToolResult:
    """
    Detect dimensions not attached to part geometry and cloud them.

    Select drawings in the Document Manager first or pass the `marks` parameter.
    """
    total_unattached = 0
    total_checked = 0
    total_degraded = 0
    total_clouds_drawn = 0
    total_cloud_failures = 0

    # Per drawing: read its DXF, collect attach targets, find unattached
    # dimension points, cloud each in the sheet view, then commit
    def _process(handler: TeklaDrawingHandler, drawing: TeklaDrawing, dxf_path: Path) -> dict[str, Any]:
        """
        Check one drawing DXF for unattached dimensions.

        Args:
            handler: Drawing handler
            drawing: Drawing to check
            dxf_path: Exported DXF path

        Returns:
            Per-drawing result
        """
        nonlocal total_unattached, total_checked, total_degraded, total_clouds_drawn, total_cloud_failures
        mark = drawing.mark
        doc = ezdxf.readfile(str(dxf_path))
        # Include hatches for rebar/bolt cross-section dot targets
        entities = resolve_entities(doc, doc.modelspace(), include_hatches=True)
        # Normalize export origin to sheet coordinates
        align_entities_to_sheet(entities)
        targets = collect_attach_targets(entities)

        checked, unattached, degraded = _collect_unattached_dimension_points(handler, targets)
        total_checked += checked
        total_unattached += len(unattached)
        total_degraded += degraded

        # Clouds go in the sheet view - dimension points are already in sheet
        # coordinates, matching the sheet view's coordinate system
        sheet_view = next((v for v in handler.get_drawing_views() if v.is_sheet), None)
        cloud_count = 0
        cloud_failures = 0
        for pt in unattached:
            bbox = BBox(pt["x"], pt["y"], pt["x"], pt["y"])
            # Half the mark-cloud margin - a dimension point needs a tighter cloud
            cloud_margin = MARK_CLOUD_MARGIN / 2
            if sheet_view is not None and draw_cloud_bbox(sheet_view.view, bbox, margin=(cloud_margin, cloud_margin), color=DrawingColors.Magenta):
                cloud_count += 1
            else:
                cloud_failures += 1

        if cloud_count > 0 and not drawing.commit_changes():
            cloud_failures += cloud_count
            cloud_count = 0

        total_clouds_drawn += cloud_count
        total_cloud_failures += cloud_failures
        logger.info("check_for_unattached_dimensions: '%s' - %d unattached of %d checked", mark, len(unattached), checked)
        return {
            "mark": mark,
            "status": "success",
            "dimension_points_checked": checked,
            "unattached": len(unattached),
            "degraded_dimensions": degraded,
            "clouds_drawn": cloud_count,
            "cloud_failures": cloud_failures,
            "unattached_points": unattached,
        }

    per_drawing_results = _run_dxf_drawing_check(
        marks,
        busy_message="A drawing is currently open. Close it first with `close_drawing` before running the attachment check.",
        log_prefix="check_for_unattached_dimensions",
        process=_process,
    )

    drawing_count = len(per_drawing_results)
    succeeded_count = sum(1 for r in per_drawing_results if r["status"] == "success")
    failed_count = drawing_count - succeeded_count
    status = "success" if failed_count == 0 else "error" if succeeded_count == 0 else "partial"

    logger.info("check_for_unattached_dimensions: %d/%d drawings, %d unattached points", succeeded_count, drawing_count, total_unattached)
    result: dict[str, Any] = {
        "status": status,
        "drawings_selected": drawing_count,
        "drawings_succeeded": succeeded_count,
        "drawings_failed": failed_count,
        "dimension_points_checked": total_checked,
        "total_unattached": total_unattached,
        "degraded_dimensions": total_degraded,
        "clouds_drawn": total_clouds_drawn,
        "cloud_failures": total_cloud_failures,
        "per_drawing": per_drawing_results,
    }
    return ToolResult(structured_content=flag_empty_scope(result, marks, "No drawing marks given, nothing checked"))
