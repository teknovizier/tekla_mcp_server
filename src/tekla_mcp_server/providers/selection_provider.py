"""
Selection tools provider for Tekla MCP server.

Uses LocalProvider for modular organization and callable decorator pattern.
"""

import os
from pathlib import Path
from typing import Annotated, Literal

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import Field

from tekla_mcp_server.filter_fields import FILTER_FILE_EXTENSIONS, normalize_filter_name
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import FilterCondition, FilterGroup, SelectionMode
from tekla_mcp_server.utils import mcp_handler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.wrappers.model_object import TeklaModelObject, wrap_model_objects
from tekla_mcp_server.tekla.filter_builder import FILTER_ADAPTER, build_filter_expression, prepare_filter_tree
from tekla_mcp_server.tekla.loader import ArrayList, Filter, FilterExpressionFileType
from tekla_mcp_server.tekla.utils import refresh_attribute_files


selection_provider = LocalProvider()

# Prefix of the file `create_filter` writes before moving it into place
TEMPORARY_FILTER_PREFIX = "~mcp_tmp_"


@selection_provider.tool(tags={"selection"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def select_elements_by_filter(
    filter: Annotated[
        FilterGroup | FilterCondition,
        Field(description="Filter tree: a group with 'all' or 'any' (groups nest), or a single condition. Fields and object types are listed in `tekla://filters/fields`"),
    ],
    object_types: Annotated[list[str], Field(description="Object types to select, e.g. ['part'] or ['part', 'bolt']")] = ["part"],
) -> ToolResult:
    """
    Selects model objects matching a filter tree.

    A condition uses either `field` (e.g. 'part.profile', 'bolt.size') or `attribute` (a UDA of `category`,
    or a report property such as 'MAINPART.CLASS_ATTR' with category 'template'). Attribute names are
    case-sensitive, so read them first, e.g. with `get_elements_properties`.

    Values:
    A list value matches any of its values, or none of them for a negative operator.
    '*', '?', '%' and '$' in a text value are Tekla wildcards, '|' is matched literally.
    Text matching is case-sensitive. Numeric fields take numbers only, use a list or a range.
    Fields with readable values (e.g. 'bolt.site_workshop') accept only 'Is Equal' and 'Is Not Equal'.
    'part.element_type' takes names like 'Wall' or keys like 'CONCRETE_WALL' in any case.

    Unset attributes:
    A negative text operator ('Is Not Equal', 'Not Contains', ...) or any number comparison on a UDA skips
    objects where it is unset. To find or include them, use 'Is Equal' '' (in an 'any' group to include).
    Report properties (category 'template') read an unset value as 0, so they cannot be told apart.
    Date and boolean attributes are not checked. A UDA defined with a decimal default of 0 reads as unset at 0.

    Object types:
    A condition on a category tied to one object type, such as 'part' or 'bolt', is ignored for the other
    types: 'all' groups skip it and 'any' groups do not match through it. A type that no condition applies
    to is rejected, so list only the types the filter is about. 'object.type' conditions make groups depend
    on the type. Assembly conditions also apply to the parts of the assembly.

    Tekla allows at most 3 levels of brackets, so prefer list values over 'any' groups of single values.

    ### EXAMPLES
    # Walls with a profile starting with '200'
    {"filter": {"all": [
        {"field": "part.element_type", "op": "Is Equal", "value": "Wall"},
        {"field": "part.profile", "op": "Starts With", "value": "200"}
    ]}}

    # Parts in phase 2 whose assembly prefix is 'SB' or whose HEIGHT report property is over 2000
    {"filter": {"all": [
        {"field": "part.phase", "op": "Is Equal", "value": 2},
        {"any": [
            {"field": "assembly.prefix", "op": "Is Equal", "value": "SB"},
            {"attribute": "HEIGHT", "category": "template", "op": "Greater Than", "value": 2000}
        ]}
    ]}}

    # Assemblies whose main part class is 18, 23 or 31 (report property)
    {"object_types": ["assembly"], "filter":
        {"attribute": "MAINPART.CLASS_ATTR", "category": "template", "op": "Is Equal", "value": [18, 23, 31]}}

    # Site bolts of diameter 16
    {"object_types": ["bolt"], "filter": {"all": [
        {"field": "bolt.site_workshop", "op": "Is Equal", "value": "site"},
        {"field": "bolt.size", "op": "Is Equal", "value": 16}
    ]}}
    """
    tree = FILTER_ADAPTER.validate_python(filter)
    expression = build_filter_expression(prepare_filter_tree(tree), object_types)

    model = TeklaModel()
    objects_to_select = model.get_objects_by_filter(expression)
    TeklaModel.select_objects(objects_to_select)

    count = objects_to_select.GetSize()
    logger.info("Selected %s objects by filter", count)
    return ToolResult(
        structured_content={
            "status": "success" if count else "warning",
            "selected_count": count,
        }
    )


@selection_provider.tool(tags={"selection", "filters"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def create_filter(
    filter_name: Annotated[str, Field(description="Name of the filter file, without extension")],
    filter_type: Annotated[Literal["selection", "view"], Field(description="'selection' writes a selection filter (.SObjGrp), 'view' a view filter (.VObjGrp)")],
    filter: Annotated[
        FilterGroup | FilterCondition,
        Field(description="Filter tree, the same as for `select_elements_by_filter`. Fields and object types are listed in `tekla://filters/fields`"),
    ],
    object_types: Annotated[
        list[str],
        Field(description="Object types the filter matches, e.g. ['part'] or ['part', 'rebar', 'bolt']. A view filter shows only these types and hides all others"),
    ],
    overwrite: Annotated[bool, Field(description="Replace a filter of the same name and type in the model's attributes folder")] = False,
) -> ToolResult:
    """
    Saves a filter as a Tekla selection filter or view filter.

    An existing filter is replaced only when `overwrite` is set. A model
    filter hides a firm or project filter of the same name. The result reports how many objects of the
    model match now.
    """
    # Check the whole request before touching any file
    stem = normalize_filter_name(filter_name, filter_type)
    tree = FILTER_ADAPTER.validate_python(filter)
    expression = build_filter_expression(prepare_filter_tree(tree), object_types)

    model = TeklaModel()
    attributes = Path(model.model_path) / "attributes"
    if not attributes.is_dir():
        raise RuntimeError(f"The model has no attributes folder at '{attributes}'")
    file_name = f"{stem}{FILTER_FILE_EXTENSIONS[filter_type]}"
    # Windows file names ignore case, so an existing filter keeps its own spelling
    path = next((f for f in attributes.iterdir() if f.name.lower() == file_name.lower()), attributes / file_name)
    existed = path.exists()
    if existed and not overwrite:
        raise ValueError(f"A {filter_type} filter named '{path.stem}' already exists in the model. Set `overwrite` to replace it.")

    # Tekla writes a temporary file first, so a failed write never damages the filter it replaces
    file_type = FilterExpressionFileType.OBJECT_GROUP_SELECTION if filter_type == "selection" else FilterExpressionFileType.OBJECT_GROUP_VIEW
    temporary_stem = attributes / f"{TEMPORARY_FILTER_PREFIX}{path.stem}"
    try:
        # Tekla appends the extension and returns the path it wrote
        written = Path(str(Filter(expression).CreateFile(file_type, str(temporary_stem))))
    except Exception as e:
        raise ValueError(f"Tekla could not write the filter '{stem}': {str(e).splitlines()[0]}") from e
    try:
        if not written.is_file():
            raise RuntimeError(f"Tekla did not write the filter file '{written}'")
        os.replace(written, path)
    finally:
        written.unlink(missing_ok=True)

    # The filter lists behind `tekla://filters/*` and `apply_view_filter` are cached
    refresh_attribute_files()
    matching = model.get_objects_by_filter(expression).GetSize()
    logger.info("Created %s filter '%s' matching %d objects", filter_type, path, matching)
    return ToolResult(
        structured_content={
            "status": "success",
            "filter_name": path.stem,
            "filter_type": filter_type,
            "path": str(path),
            "overwritten": existed,
            "matching_objects": matching,
            "note": "Tekla reads its filter lists when a dialog opens, so reopen the view properties or filter dialog to see this filter there.",
        }
    )


@selection_provider.tool(tags={"selection"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def select_elements_by_filter_name(
    filter_name: Annotated[str, Field(description="Name of the Tekla filter to apply")],
) -> ToolResult:
    """
    Selects elements applying an existing Tekla filter.

    Use the `tekla://filters/selection` resource to discover available filters.
    """
    model = TeklaModel()
    objects_to_select = model.get_objects_by_filter(filter_name)
    TeklaModel.select_objects(objects_to_select)
    logger.info("Selected %s elements by named filter", objects_to_select.GetSize())
    return ToolResult(
        structured_content={
            "status": "success" if objects_to_select.GetSize() else "warning",
            "selected_count": objects_to_select.GetSize(),
        }
    )


@selection_provider.tool(tags={"selection"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def select_elements_by_guid(
    guids: Annotated[list[str], Field(description="List of GUIDs to select (e.g. from `get_elements_properties`)", min_length=1)],
) -> ToolResult:
    """
    Selects elements by their GUID.

    GUIDs not in the model are reported in `missing_guids`. If none is found, the selection is
    cleared so a later tool cannot act on a stale selection.
    """
    model = TeklaModel()
    objects_to_select, selected_guids, missing_guids = model.resolve_guids(guids)

    TeklaModel.select_objects(objects_to_select)
    logger.info("Selected %s elements by GUID (missing: %s)", len(selected_guids), missing_guids)
    if not selected_guids:
        raise ValueError(f"None of the GUIDs were found in the model: {missing_guids}")

    return ToolResult(
        structured_content={
            "status": "partial" if missing_guids else "success",
            "selected_count": len(selected_guids),
            "selected_guids": selected_guids,
            "missing_guids": missing_guids,
        }
    )


@selection_provider.tool(tags={"selection"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def select_related_elements(
    mode: Annotated[SelectionMode, Field(description="Selection mode: 'Assembly', 'Main Part' or 'Parts'")],
    include_embeds: Annotated[bool, Field(description="Only for 'Parts' mode: also select embedded details inside the assembly")] = False,
) -> ToolResult:
    """
    Selects the top-level assemblies, their main parts or all their parts for the selected elements.

    'Parts' selects every part of the top-level assembly, including parts in subassemblies, without reinforcement.
    Embedded details are left out unless `include_embeds` is set. For example, selecting one layer or the
    assembly of a sandwich wall selects its inner layer, insulation and outer layer.
    """
    selected_objects = TeklaModel().get_selected_objects()

    processed_count = 0
    selected_object_types = {"Assembly": "selected_assemblies", "Main Part": "selected_main_parts", "Parts": "selected_parts"}[mode]

    filtered_parts = ArrayList()
    # Several selected elements can share one assembly, so add each object once in every mode
    seen_guids: set[str] = set()

    def add_once(obj: TeklaModelObject) -> None:
        """Add an object to the new selection unless it is there already."""
        if obj.guid not in seen_guids:
            seen_guids.add(obj.guid)
            filtered_parts.Add(obj.model_object)

    for selected_object in wrap_model_objects(selected_objects):
        try:
            assembly = selected_object.get_top_level_assembly()
        except TypeError:
            logger.error("Failed to get top level assembly for the element %s", selected_object.guid)
            continue
        if assembly is None:
            logger.debug("No top-level assembly for %s, skipping", selected_object.guid)
            continue
        if mode == "Assembly":
            add_once(assembly)
        elif mode == "Main Part":
            try:
                add_once(assembly.main_part)
            except ValueError:
                logger.warning("Assembly %s has no main part, skipping", assembly.guid)
                continue
        elif mode == "Parts":
            for part in assembly.get_all_parts(include_embeds):
                add_once(part)
        processed_count += 1

    TeklaModel.select_objects(filtered_parts)
    logger.info("Selected %s elements as '%s'", filtered_parts.Count, mode)
    return ToolResult(
        structured_content={
            "status": "success" if filtered_parts.Count else "warning",
            "selected_count": selected_objects.GetSize(),
            "processed_count": processed_count,
            f"{selected_object_types}_count": filtered_parts.Count,
        }
    )
