"""
Resources provider for Tekla MCP server.

Provides read-only data resources for discovery and metadata.
"""

from dataclasses import asdict
from typing import Any

from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.server.providers import LocalProvider

from tekla_mcp_server.config import get_config
from tekla_mcp_server.filter_fields import CATEGORIES, FIELDS, OBJECT_TYPES, OPS_BY_KIND
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import element_type_name
from tekla_mcp_server.tekla.loader import Grid, ViewHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.utils import get_all_materials, get_all_rebar_items, get_macros, get_available_attribute_files, get_report_templates
from tekla_mcp_server.utils import build_grid_axis, json_resource, mcp_handler


resources_provider = LocalProvider()


@resources_provider.resource("tekla://components")
@mcp_handler(scope="resource")
def get_component_list() -> ResourceResult:
    """
    Returns mapping of Tekla component names to config keys.

    Use this to find the config key for a component, then call
    `tekla://components/{component_key}` to get the property schema.
    """
    data = {comp.get("tekla_name"): key for key, comp in get_config().base_components.items() if comp.get("tekla_name")}
    logger.debug("Retrieved %d components", len(data))
    return json_resource(data)


@resources_provider.resource("tekla://components/{component_key}")
@mcp_handler(scope="resource")
def get_component_schema(component_key: str) -> ResourceResult:
    """
    Returns the custom_properties schema for a specific component.
    """
    component = get_config().base_components.get(component_key)
    if component:
        description = component.get("description", "")
        custom_props = component.get("custom_properties", {})
        schema = {"description": description, "custom_properties": custom_props}
        logger.debug("Retrieved schema for component '%s'", component_key)
        return json_resource(schema)
    logger.warning("Component schema not found for key '%s'", component_key)
    return ResourceResult(contents=[])


@resources_provider.resource("tekla://catalog/materials")
@mcp_handler(scope="resource")
def get_materials_resource() -> ResourceResult:
    """
    Returns all available materials from Tekla catalog.
    """
    materials = get_all_materials()
    logger.debug("Retrieved %d materials", len(materials))
    return json_resource(materials)


@resources_provider.resource("tekla://catalog/rebars")
@mcp_handler(scope="resource")
def get_rebars_resource() -> ResourceResult:
    """
    Returns all available rebar grades and sizes from Tekla catalog.
    """
    rebars = get_all_rebar_items()
    logger.debug("Retrieved %d rebars", len(rebars))
    return json_resource(rebars)


@resources_provider.resource("tekla://macros")
@mcp_handler(scope="resource")
def get_macro_list() -> ResourceResult:
    """
    Returns a list of available Tekla macros from XS_MACRO_DIRECTORY.
    """
    macros = get_macros()
    logger.debug("Retrieved %d macros", len(macros))
    return json_resource(macros)


@resources_provider.resource("tekla://reports")
@mcp_handler(scope="resource")
def get_report_template_list() -> ResourceResult:
    """
    Returns a list of available Tekla report template names.
    """
    templates = get_report_templates()
    logger.debug("Retrieved %d report templates", len(templates))
    return json_resource(templates)


@resources_provider.resource("tekla://element_types")
@mcp_handler(scope="resource")
def get_element_types() -> ResourceResult:
    """
    Returns a list of available Tekla element types and their corresponding class numbers.

    `name` is a readable name 'part.element_type' takes in filter trees, e.g. 'Wall' for 'CONCRETE_WALL'.
    """
    element_types = [{**entry, "name": element_type_name(entry["type"])} for entry in get_config().get_element_types_list()]
    logger.debug("Retrieved %d element types", len(element_types))
    return json_resource(element_types)


@resources_provider.resource("tekla://filters/selection")
@mcp_handler(scope="resource")
def get_selection_filter_list() -> ResourceResult:
    """
    Returns a list of available Tekla selection filter names from .SObjGrp files.
    """
    filters = get_available_attribute_files(".SObjGrp") + ["standard"]
    logger.debug("Retrieved %d selection filters", len(filters))
    return json_resource(filters)


@resources_provider.resource("tekla://filters/view")
@mcp_handler(scope="resource")
def get_view_filter_list() -> ResourceResult:
    """
    Returns a list of available Tekla view filter names from .VObjGrp files.
    """
    filters = get_available_attribute_files(".VObjGrp") + ["standard"]
    logger.debug("Retrieved %d view filters", len(filters))
    return json_resource(filters)


@resources_provider.resource("tekla://filters/fields")
@mcp_handler(scope="resource")
def get_filter_fields() -> ResourceResult:
    """
    Returns the fields, attribute categories, operators and object types for filter trees.

    A condition on a category tied to one object type (e.g. 'part', 'bolt') is ignored for the other
    object types. Fields of kind 'choice' take only the listed words and the operators 'Is Equal'
    and 'Is Not Equal'. '*' and '?' in text values are always wildcards.
    """
    fields = {}
    for name, spec in FIELDS.items():
        entry: dict[str, Any] = {"kind": spec.kind, "operators": list(spec.ops), "description": spec.description}
        if spec.values:
            entry.update(kind="choice", values=sorted(spec.values))
        elif spec.expanded:
            # Reinforcement classes are rebar classes, not part classes, so 'rebar.class' covers them
            names = [element_type_name(t["type"]) for t in get_config().get_element_types_list() if t["material"] != "MATERIAL_REINFORCEMENT"]
            entry.update(kind="choice", values=names, note="Names or keys of `tekla://element_types`, in any case")
        fields[name] = entry
    data = {
        "fields": fields,
        "attribute_categories": sorted(CATEGORIES),
        "operators_by_kind": {kind: list(ops) for kind, ops in OPS_BY_KIND.items()},
        "object_types": sorted(OBJECT_TYPES),
    }
    logger.debug("Retrieved %d filter fields", len(FIELDS))
    return json_resource(data)


@resources_provider.resource("tekla://phases")
@mcp_handler(scope="resource")
def get_phase_list() -> ResourceResult:
    """
    Returns a list of all phases in the current Tekla model.
    """
    tekla_model = TeklaModel()
    phases = tekla_model.get_phases()

    phase_list = []
    current_phase = None
    for phase in phases:
        is_current = phase.IsCurrentPhase
        if is_current == 1:
            current_phase = phase.PhaseNumber
        phase_list.append(
            {
                "phase_number": phase.PhaseNumber,
                "phase_name": phase.PhaseName,
                "phase_comment": phase.PhaseComment,
            }
        )

    logger.debug("Retrieved %d phases, current: %s", len(phase_list), current_phase)
    return json_resource({"phases": phase_list, "current_phase": current_phase})


@resources_provider.resource("tekla://grids")
@mcp_handler(scope="resource")
def get_grid_list() -> ResourceResult:
    """
    Returns rectangular grid data from the current Tekla model.
    """
    tekla_model = TeklaModel()
    enumerator = tekla_model.model.GetModelObjectSelector().GetAllObjectsWithType(Grid.ModelObjectEnum.GRID)
    grid_data = []
    while enumerator.MoveNext():
        grid = enumerator.Current

        # Every grid line is returned. Unlabeled lines get a None label
        grid_data.append(
            {
                "guid": grid.Identifier.GUID.ToString(),
                "name": grid.Name,
                "axes": {
                    "x": build_grid_axis(grid.CoordinateX, grid.LabelX),
                    "y": build_grid_axis(grid.CoordinateY, grid.LabelY),
                    "z": build_grid_axis(grid.CoordinateZ, grid.LabelZ),
                },
            }
        )
    logger.debug("Retrieved %d grids", len(grid_data))
    return json_resource({"grids": grid_data})


@resources_provider.resource("tekla://views")
@mcp_handler(scope="resource")
def get_model_view_list() -> ResourceResult:
    """
    Returns all model views in the current Tekla model and whether each one is open.
    """
    visible_ids = set()
    visible_enum = ViewHandler.GetVisibleViews()
    while visible_enum.MoveNext():
        visible_ids.add(visible_enum.Current.Identifier.ID)

    view_data = []
    view_enum = ViewHandler.GetAllViews()
    while view_enum.MoveNext():
        view = view_enum.Current
        view_data.append(
            {
                "name": view.Name,
                "is_visible": view.Identifier.ID in visible_ids,
                "view_filter": view.ViewFilter,
            }
        )
    logger.debug("Retrieved %d model views, %d visible", len(view_data), len(visible_ids))
    return json_resource({"views": view_data})


@resources_provider.resource("tekla://reference_models")
@mcp_handler(scope="resource")
def get_reference_model_list() -> ResourceResult:
    """
    Returns reference models in the current Tekla model.
    """
    tekla_model = TeklaModel()
    reference_model_data = [
        {
            "guid": reference_model.guid,
            "title": reference_model.title,
            "file_name": reference_model.file_name,
            "revisions": [asdict(revision) for revision in reference_model.revisions],
        }
        for reference_model in tekla_model.get_reference_models()
    ]
    logger.debug("Retrieved %d reference models", len(reference_model_data))
    return json_resource({"reference_models": reference_model_data})


@resources_provider.resource("tekla://connection_status")
@mcp_handler(scope="resource")
def check_connection_status() -> ResourceResult:
    """
    Returns the current Tekla connection status.
    """
    try:
        _ = TeklaModel()
        logger.debug("Connected to Tekla model")
        return json_resource({"connected": True, "message": "Connected to Tekla model"})
    except Exception as e:
        logger.warning("Failed to connect to Tekla model: %s", e)
        return json_resource({"connected": False, "message": f"Failed to connect: {str(e)}"})


def _parse_context_meta(path) -> dict:
    """
    Extract name (# H1) and description (## H2) from a context file.

    Args:
        path: Context file path

    Returns:
        Name, description and file stem
    """
    name = path.stem
    description = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# ") and name == path.stem:
            name = line[2:].strip()
        elif line.startswith("## "):
            description = line[3:].strip()
            break
    return {"name": name, "description": description, "file": path.stem}


@resources_provider.resource("project://context")
@mcp_handler(scope="resource")
def get_context_index() -> ResourceResult:
    """
    Returns an index of available project context files.

    Each entry contains the context name, a short description,
    and the file key to use with `project://context/{file}`.
    """
    folder = get_config().context_folder
    index = [_parse_context_meta(f) for f in sorted(folder.glob("*.md"))] if folder.exists() else []
    logger.debug("Retrieved context index: %d files", len(index))
    return json_resource(index)


@resources_provider.resource("project://context/{file}")
@mcp_handler(scope="resource")
def get_context(file: str) -> ResourceResult:
    """
    Returns the full content of a specific project context file.

    Use `project://context` first to discover available file keys.
    """
    folder = get_config().context_folder.resolve()
    path = (folder / f"{file}.md").resolve()
    if not path.exists() or not path.is_relative_to(folder):
        logger.warning("Context file not found: %s", file)
        return ResourceResult(contents=[])
    content = path.read_text(encoding="utf-8")
    logger.debug("Retrieved context file '%s', %d chars", file, len(content))
    return ResourceResult(contents=[ResourceContent(content=content, mime_type="text/markdown")])
