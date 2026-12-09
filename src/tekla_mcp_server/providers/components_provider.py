"""
Components tools provider for Tekla MCP server.

Uses LocalProvider for modular organization and callable decorator pattern.
"""

from typing import Any, Annotated
from pydantic import Field

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult

from tekla_mcp_server.config import get_config
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import BaseComponent, ComponentType, TYPE_DEFAULTS
from tekla_mcp_server.utils import mcp_handler
from tekla_mcp_server.providers.operations_provider import run_macro
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.component_handlers import HandlerRegistry
from tekla_mcp_server.tekla.loader import CustomPart, Int32, Part
from tekla_mcp_server.tekla.utils import ensure_macro_installed, ensure_transformation_plane, find_catalog_component, get_wall_pairs, insert_component, insert_detail, wait_for_macro


components_provider = LocalProvider()


def _wanted_component_names(component_names: list[str]) -> dict[str, str]:
    """
    Map the lowercased component names to their given spelling.

    Args:
        component_names: Component names as given by the caller

    Returns:
        Lowercased name -> trimmed name

    Raises:
        ValueError: If every name is blank
    """
    wanted = {name.strip().lower(): name.strip() for name in component_names if name.strip()}
    if not wanted:
        raise ValueError("`component_names` must contain at least one non-blank name")
    return wanted


def _manage_components_on_selected_objects(
    callback: Any,
    component: BaseComponent,
    custom_properties_errors: list[str] | None = None,
    *args: Any,
    **kwargs: Any,
) -> ToolResult:
    """
    Apply a component callback to the selected objects.

    Args:
        callback: Per-object component action
        component: Component to apply
        custom_properties_errors: Custom property errors
        *args: Extra callback args
        **kwargs: Extra callback kwargs

    Returns:
        Tool result with counts

    Raises:
        ValueError: If the component type is unsupported
    """
    model = TeklaModel()
    selected_objects = model.get_selected_objects()
    if component.component_type in [ComponentType.DETAIL, ComponentType.COMPONENT]:
        return _process_detail_or_component(selected_objects, callback, model, component, custom_properties_errors, *args, **kwargs)
    elif component.component_type in [ComponentType.SEAM, ComponentType.CONNECTION]:
        return _process_seam_or_connection(selected_objects, callback, model, component, custom_properties_errors, *args, **kwargs)
    raise ValueError(f"Unsupported component type: {component.component_type}")


def _process_detail_or_component(
    selected_objects: Any,
    callback: Any,
    model: TeklaModel,
    component: BaseComponent,
    custom_properties_errors: list[str] | None = None,
    *args: Any,
    **kwargs: Any,
) -> ToolResult:
    """
    Apply a detail or component callback to each selected part.

    Args:
        selected_objects: Selected model objects
        callback: Per-object component action
        model: Tekla model
        component: Component to apply
        custom_properties_errors: Custom property errors
        *args: Extra callback args
        **kwargs: Extra callback kwargs

    Returns:
        Tool result with counts
    """
    processed_count = 0
    processed_components_count = 0
    errors: list[dict[str, Any]] = []
    skipped_objects: list[dict[str, str]] = []
    for selected_object in selected_objects:
        # Any part can host a component.
        # A component that needs a specific host, like the lifting anchor, rejects others in its handler
        if not isinstance(selected_object, Part):
            skipped_objects.append({"guid": selected_object.Identifier.GUID.ToString(), "type": type(selected_object).__name__})
            continue
        # Isolate per-object failures so one bad element (e.g. a non-concrete
        # beam rejected by a handler) does not abort the whole batch and discard
        # the components already inserted for earlier elements.
        try:
            success = callback(model, component, selected_object, *args, **kwargs)
            if success:
                processed_components_count += success
        except Exception as e:
            guid = selected_object.Identifier.GUID.ToString()
            logger.exception("Failed to process component on %s", guid)
            errors.append({"guid": guid, "error": str(e)})
        processed_count += 1

    commit_success: bool | None = None
    if processed_components_count > 0:
        commit_success = model.commit_changes()
        if not commit_success:
            logger.error("commit_changes() failed after processing %s components", processed_components_count)

    if commit_success is False:
        status = "error"
    elif processed_components_count and errors:
        status = "partial"
    elif processed_components_count:
        status = "success"
    elif errors:
        # Every object failed, which is an error, not just a call that had nothing to do
        status = "error"
    else:
        status = "warning"

    logger.info("Processed %s elements, %s components, skipped %s non-part objects", processed_count, processed_components_count, len(skipped_objects))
    result: dict = {
        "status": status,
        "selected_count": selected_objects.GetSize(),
        "processed_count": processed_count,
        "processed_components_count": processed_components_count,
        "errors": errors,
        "skipped_objects": skipped_objects,
    }
    if commit_success is not None:
        result["commit_success"] = commit_success
    return ToolResult(structured_content=result)


def _process_seam_or_connection(
    selected_objects: Any,
    callback: Any,
    model: TeklaModel,
    component: BaseComponent,
    custom_properties_errors: list[str] | None = None,
    *args: Any,
    **kwargs: Any,
) -> ToolResult:
    """
    Apply a seam or connection callback to a selected wall pair.

    Args:
        selected_objects: Selected model objects
        callback: Per-pair component action
        model: Tekla model
        component: Component to apply
        custom_properties_errors: Custom property errors
        *args: Extra callback args
        **kwargs: Extra callback kwargs

    Returns:
        Tool result with counts

    Raises:
        ValueError: If not exactly two elements are selected
    """
    count = selected_objects.GetSize()
    if count == 1:
        raise ValueError("Only one element selected. Please select two elements.")
    if count > 2:
        raise ValueError(f"More than two elements selected. Expected 2, got {count}.")

    processed_pairs_count = 0
    processed_components_count = 0
    errors: list[dict[str, Any]] = []

    wall_pairs = get_wall_pairs(selected_objects)
    for pair in wall_pairs:
        # Isolate per-pair failures so one bad pair does not abort the whole batch.
        try:
            success = callback(model, component, pair[1], pair[0], *args, **kwargs)
            if success:
                processed_components_count += success
        except Exception as e:
            logger.exception("Failed to process seam/connection on a wall pair")
            errors.append({"error": str(e)})
        processed_pairs_count += 1

    commit_success: bool | None = None
    if processed_components_count > 0:
        commit_success = model.commit_changes()
        if not commit_success:
            logger.error("commit_changes() failed after processing %s component pairs", processed_components_count)

    if commit_success is False:
        status = "error"
    elif processed_components_count and errors:
        status = "partial"
    elif processed_components_count:
        status = "success"
    elif errors:
        # Every object failed, which is an error, not just a call that had nothing to do
        status = "error"
    else:
        status = "warning"

    logger.info("Processed %s element pairs, %s components", processed_pairs_count, processed_components_count)
    result: dict = {
        "status": status,
        "selected_count": selected_objects.GetSize(),
        "processed_pairs_count": processed_pairs_count,
        "processed_components_count": processed_components_count,
        "errors": errors,
    }
    if commit_success is not None:
        result["commit_success"] = commit_success
    return ToolResult(structured_content=result)


@ensure_transformation_plane
def _put_single_component(model: TeklaModel, component: BaseComponent, selected_object: Any, *args: Any) -> int:
    """
    Insert a component into one object.

    Args:
        model: Tekla model
        component: Component to insert
        selected_object: Host object
        *args: Unused extra args

    Returns:
        Number of inserted components
    """
    handler = HandlerRegistry.get(component.name)

    context = {}
    if handler and hasattr(handler, "pre_process"):
        context = handler.pre_process(component, selected_object)

    if component.number == -1:
        counter = int(insert_detail(selected_object, component, selected_object.GetCoordinateSystem().Origin))
        logger.debug("Inserted %s custom detail components", counter)
    else:
        counter = int(insert_component(selected_object, component))
        logger.debug("Inserted %s components", counter)

    if handler and hasattr(handler, "post_process"):
        counter = handler.post_process(component, selected_object, counter, context)

    return counter


@ensure_transformation_plane
def _modify_single_component(model: TeklaModel, component: BaseComponent, selected_object: Any, *args: Any) -> int:
    """
    Modify matching components on one object.

    Args:
        model: Tekla model
        component: Component with new properties
        selected_object: Host object
        *args: Unused extra args

    Returns:
        Number of modified components
    """
    counter = 0
    component_def = get_config().get_component_by_tekla_name(component.name)
    has_schema = bool(component_def and component_def.get("custom_properties"))

    comp_enum = selected_object.GetComponents()
    while comp_enum.MoveNext():
        comp = comp_enum.Current
        # Names are matched regardless of case, like `remove_components` does
        if comp.Name and comp.Name.lower() == component.name.strip().lower():
            if component.properties:
                for key, value in component.properties.items():
                    if not has_schema and isinstance(value, int):
                        value = float(value)
                    comp.SetAttribute(key, value)
            if comp.Modify():
                counter += 1

    logger.info("Modified %s '%s' components", counter, component.name)
    return counter


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def put_components(
    component_name: Annotated[str, Field(description="The Tekla name of the component (e.g. 'Lifting Anchor', 'MeshBars')")],
    properties_set: Annotated[str, Field(description="The name of the Tekla component properties set to use")] = "standard",
    custom_properties: Annotated[dict[str, Any], Field(description="Custom properties to apply to the component")] = {},
) -> ToolResult:
    """
    Inserts Tekla components into the selected objects.

    ## INSTRUCTIONS
    - First read `tekla://components` to discover available components.
    - Then read `tekla://components/{component_key}` to get custom properties for a specific component.
    - Use Tekla config keys (e.g. `SpacBarsBottPri`, `BottGradePri`) as property names, NOT user-friendly descriptions.
    - Example: For 'MeshBars', read the schema to get: `SpacBarsBottPri` for 'bottom primary bars spacing', `BottGradePri` for 'bottom primary bars reinforcement grade'.
    - A component not listed in `tekla://components` must exist in Tekla's component catalog, otherwise nothing is inserted.
    """
    component = BaseComponent(name=component_name, properties_set=properties_set, custom_properties=custom_properties or None)
    # Configured components are trusted, as the catalog does not list some of them by name (e.g. 'Lifting Anchor').
    # Any other name must be in the catalog: Tekla's failed insert of an unknown one still leaves its input point behind
    if not get_config().get_component_by_tekla_name(component.name):
        catalog_name = find_catalog_component(component.name)
        if catalog_name is None:
            raise ValueError(f"Component '{component.name}' is neither in `tekla://components` nor in Tekla's component catalog")
        component.name = catalog_name

    result = _manage_components_on_selected_objects(_put_single_component, component)
    return result


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def remove_components(
    component_names: Annotated[list[str], Field(min_length=1, description="Tekla names of the components to remove, as returned by `get_components` (e.g. 'Lifting Anchor', 'MeshBars')")],
) -> ToolResult:
    """
    Remove components with the given names from selected elements.
    """
    wanted = _wanted_component_names(component_names)
    model = TeklaModel()
    selected_objects = list(model.get_selected_objects())

    matches: dict[str, Any] = {}  # component GUID -> component
    hosts: dict[str, list[Any]] = {}  # component GUID -> selected parts that hold it
    for obj in selected_objects:
        # Only Part and CustomPart support GetComponents()
        if not isinstance(obj, (Part, CustomPart)):
            continue
        for comp in obj.GetComponents():
            if comp.Name and comp.Name.lower() in wanted:
                # A connection between two selected parts is returned by both, keep it once
                guid = str(comp.Identifier.GUID)
                matches.setdefault(guid, comp)
                hosts.setdefault(guid, []).append(obj)

    found_names = {comp.Name.lower() for comp in matches.values()}
    not_found = [name for key, name in wanted.items() if key not in found_names]

    removed: dict[str, int] = {}
    cleanup_hosts: dict[str, dict[int, Any]] = {}  # component name -> host part ID -> host part
    kept_on_hosts: dict[str, set[int]] = {}  # component name -> IDs of host parts where a delete failed
    failed_count = 0
    for guid, comp in matches.items():
        # An exception must not abort the loop, the components deleted so far still need the cleanup and commit
        try:
            deleted = comp.Delete()
        except Exception as e:
            logger.exception("Deleting component '%s' (%s) raised: %s", comp.Name, comp.Identifier.GUID, str(e))
            deleted = model.model.SelectModelObject(comp.Identifier) is None
        if deleted:
            removed[comp.Name] = removed.get(comp.Name, 0) + 1
            for host in hosts[guid]:
                cleanup_hosts.setdefault(comp.Name, {})[host.Identifier.ID] = host
        else:
            failed_count += 1
            kept_on_hosts.setdefault(comp.Name, set()).update(host.Identifier.ID for host in hosts[guid])
            logger.warning("Failed to delete component '%s' (%s)", comp.Name, comp.Identifier.GUID)

    # Handlers clean up objects their component created outside itself (e.g. lifting anchor recess cuts).
    # The cleanup works per part, not per component, so a part that still holds one of these components
    # after a failed delete is left alone and keeps all its recesses
    cleaned_count = 0
    for name, parts in cleanup_hosts.items():
        handler = HandlerRegistry.get(name)
        cleanable = [part for part_id, part in parts.items() if part_id not in kept_on_hosts.get(name, set())]
        if handler and hasattr(handler, "post_remove") and cleanable:
            cleaned_count += handler.post_remove(cleanable)

    commit_success: bool | None = None
    if removed:
        commit_success = model.commit_changes()
        if not commit_success:
            logger.error("commit_changes() failed after removing %s components", sum(removed.values()))

    if commit_success is False or (matches and not removed):
        status = "error"
    elif not matches:
        status = "warning"
    elif failed_count or not_found:
        status = "partial"
    else:
        status = "success"
    logger.info("Removed components: %s, failed: %s, not found: %s, cleaned up objects: %s", removed, failed_count, not_found, cleaned_count)
    result: dict[str, Any] = {
        "status": status,
        "selected_count": len(selected_objects),
        "removed": removed,
        "not_found": not_found,
        "failed_count": failed_count,
        "cleaned_count": cleaned_count,
    }
    if commit_success is not None:
        result["commit_success"] = commit_success
    return ToolResult(structured_content=result)


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def explode_components(
    component_names: Annotated[list[str], Field(min_length=1, description="Tekla names of the components to explode, as returned by `get_components`")],
) -> ToolResult:
    """
    Explode components with the given names on selected elements.
    """
    # The Open API has no explode method for components, so the bundled macro runs
    # Tekla's native command on a selection made of just the matched components
    wanted = _wanted_component_names(component_names)
    model = TeklaModel()
    selected_objects = list(model.get_selected_objects())

    matches: dict[str, Any] = {}  # component GUID -> component
    for obj in selected_objects:
        # Only Part and CustomPart support GetComponents()
        if not isinstance(obj, (Part, CustomPart)):
            continue
        for comp in obj.GetComponents():
            if comp.Name and comp.Name.lower() in wanted:
                # A connection between two selected parts is returned by both, keep it once
                matches.setdefault(str(comp.Identifier.GUID), comp)

    found_names = {comp.Name.lower() for comp in matches.values()}
    not_found = [name for key, name in wanted.items() if key not in found_names]

    exploded: dict[str, int] = {}
    failed_count = 0
    commit_success: bool | None = None
    if matches:
        EXPLODE_COMPONENTS_MACRO = "TeklaMCPExplodeSelectedComponents.cs"
        ensure_macro_installed(EXPLODE_COMPONENTS_MACRO, category="modeling")
        try:
            # The macro explodes whatever is selected, so it must not run on the caller's own selection
            if not TeklaModel.select_objects(matches.values()):
                raise RuntimeError("Could not select the matched components, nothing was exploded.")
            macro_result = run_macro(macro_name=EXPLODE_COMPONENTS_MACRO)
            if macro_result.structured_content.get("status") != "success":
                raise RuntimeError(f"Explode macro '{EXPLODE_COMPONENTS_MACRO}' failed.")
            # RunMacro only starts the macro. Restoring the selection or checking the
            # components before it finishes would explode the wrong objects or miscount
            wait_for_macro(EXPLODE_COMPONENTS_MACRO)
        finally:
            TeklaModel.select_objects(selected_objects)

        # The macro reports no per-object result, so a component that still exists was not exploded
        for comp in matches.values():
            if model.model.SelectModelObject(comp.Identifier) is None:
                exploded[comp.Name] = exploded.get(comp.Name, 0) + 1
            else:
                failed_count += 1
                logger.warning("Component '%s' (%s) still exists after explode", comp.Name, comp.Identifier.GUID)

        if exploded:
            commit_success = model.commit_changes()
            if not commit_success:
                logger.error("commit_changes() failed after exploding %s components", sum(exploded.values()))

    if commit_success is False or (matches and not exploded):
        status = "error"
    elif not matches:
        status = "warning"
    elif failed_count or not_found:
        status = "partial"
    else:
        status = "success"
    logger.info("Exploded components: %s, failed: %s, not found: %s", exploded, failed_count, not_found)
    result: dict[str, Any] = {
        "status": status,
        "selected_count": len(selected_objects),
        "exploded": exploded,
        "not_found": not_found,
        "failed_count": failed_count,
    }
    if commit_success is not None:
        result["commit_success"] = commit_success
    return ToolResult(structured_content=result)


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": True, "destructiveHint": False})
@mcp_handler(scope="tool")
def get_components() -> ToolResult:
    """
    Gets all components attached to the currently selected elements.

    Returns component information including:
    - Component name and number.
    - Whether the component is supported by config.
    - Actual attribute values from the component instance.

    Attribute schemas with descriptions and types are returned once per component
    type in `schemas`, keyed by the `config_key` each supported instance carries.
    """
    model = TeklaModel()
    selected_objects = model.get_selected_objects()

    base_components = get_config().base_components

    components_by_tekla_name: dict[str, dict[str, Any]] = {}
    for config_key, comp_def in base_components.items():
        tekla_name = comp_def.get("tekla_name")
        if tekla_name:
            components_by_tekla_name[tekla_name] = {
                "config_key": config_key,
                "number": comp_def.get("number", -1),
                "schema": comp_def.get("custom_properties", {}),
            }

    elements_data: list[dict[str, Any]] = []
    # One schema per component type found, instances reference it by `config_key`
    schemas: dict[str, dict[str, Any]] = {}
    total_components = 0

    # Raw objects, because the wrappers have no class for a CustomPart and would drop it
    for selected_object in selected_objects:
        # Only Part and CustomPart support GetComponents()
        if not isinstance(selected_object, (Part, CustomPart)):
            continue
        object_components: list[dict[str, Any]] = []
        comp_enum = selected_object.GetComponents()

        while comp_enum.MoveNext():
            comp = comp_enum.Current
            comp_name = comp.Name
            comp_number = comp.Number

            config_match = components_by_tekla_name.get(comp_name)
            if config_match:
                supported = True
                config_key = config_match["config_key"]
                schema = config_match["schema"]
                schemas.setdefault(config_key, schema)
            else:
                supported = False
                config_key = None
                schema = None

            attributes: dict[str, Any] = {}
            if schema:
                for attr_key, attr_def in schema.items():
                    attr_type = attr_def.get("type", "str")
                    default = TYPE_DEFAULTS.get(attr_type, str())
                    # A Python int placeholder selects the double overload, which fails on int attributes
                    placeholder = Int32(0) if attr_type == "int" else default
                    is_ok, attr_value = comp.GetAttribute(attr_key, placeholder)
                    if not is_ok and attr_type == "int":
                        # Standard settings files store some int attributes as text (e.g. numbering start '1')
                        # until the component is first modified
                        is_text, text = comp.GetAttribute(attr_key, "")
                        if is_text:
                            try:
                                attr_value, is_ok = int(text), True
                            except ValueError:
                                pass
                    attributes[attr_key] = attr_value if is_ok else default

            object_components.append(
                {
                    "name": comp_name,
                    "number": comp_number,
                    "supported": supported,
                    "config_key": config_key,
                    "attributes": attributes,
                }
            )
            total_components += 1

        elements_data.append(
            {
                "guid": selected_object.Identifier.GUID.ToString(),
                "components": object_components,
            }
        )

    logger.info("Found %s components across %s elements", total_components, len(elements_data))

    return ToolResult(
        structured_content={
            "status": "success",
            "total_elements": len(elements_data),
            "total_components": total_components,
            "elements": elements_data,
            "schemas": schemas,
        }
    )


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def modify_components(
    component_name: Annotated[str, Field(description="The Tekla name of the component (e.g. 'Lifting Anchor', 'MeshBars')")],
    custom_properties: Annotated[dict[str, Any], Field(description="Custom properties to update")],
) -> ToolResult:
    """
    Modifies attributes of existing components on selected elements.

    ## INSTRUCTIONS
    - First call `get_components` to see current component values
    - Then call this tool with only the properties the user wants to change
    - Use Tekla config keys (e.g. `RecessLength`, `RecessHeight`), NOT user-friendly descriptions
    - Only properties in `custom_properties` will be modified, all others remain unchanged
    """
    component = BaseComponent(name=component_name, custom_properties=custom_properties)

    result = _manage_components_on_selected_objects(_modify_single_component, component)
    return result


@ensure_transformation_plane
def _apply_component_attributes(model: TeklaModel, component: BaseComponent, host: Any, comp: Any) -> bool:
    """Set `component.properties` on one component instance, in the plane of the part that holds it."""
    component_def = get_config().get_component_by_tekla_name(comp.Name)
    has_schema = bool(component_def and component_def.get("custom_properties"))
    for key, value in (component.properties or {}).items():
        # Without a schema the attribute type is unknown, and Tekla length attributes are doubles
        if not has_schema and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        comp.SetAttribute(key, value)
    return bool(comp.Modify())


@components_provider.tool(tags={"components"}, annotations={"readOnlyHint": False, "destructiveHint": False})
@mcp_handler(scope="tool")
def modify_components_by_names(
    component_names: Annotated[list[str], Field(min_length=1, description="Tekla names of the components to modify, as returned by `get_components`")],
    custom_properties: Annotated[dict[str, Any], Field(description="Attributes to set on every matched component, e.g. {'in': 125}")],
) -> ToolResult:
    """
    Sets the same attributes on every component with one of the given names, on selected elements.

    Use this instead of calling `modify_components` once per name when many component
    instances must change, e.g. connections that each carry a unique name.

    ## INSTRUCTIONS
    - Select the parts that hold the components first; only their components are searched
    - Names match case-insensitively; a connection shared by two selected parts is modified once
    - Use Tekla attribute names (e.g. `in`, `tpl1`) as keys, NOT user-friendly descriptions
    - Only properties in `custom_properties` are modified; all others remain unchanged
    - All changes are committed together at the end
    """
    model = TeklaModel()
    selected_objects = list(model.get_selected_objects())
    wanted = {name.strip().lower(): name.strip() for name in component_names if name.strip()}

    matches: dict[str, tuple[Any, Any]] = {}  # component GUID -> (component, a selected part that holds it)
    for obj in selected_objects:
        # Only Part and CustomPart support GetComponents()
        if not isinstance(obj, (Part, CustomPart)):
            continue
        for comp in obj.GetComponents():
            if comp.Name and comp.Name.lower() in wanted:
                # A connection between two selected parts is returned by both, modify it once
                matches.setdefault(str(comp.Identifier.GUID), (comp, obj))

    found_names = {comp.Name.lower() for comp, _ in matches.values()}
    not_found = [name for key, name in wanted.items() if key not in found_names]

    # Validate the attributes once per component name: names with a config schema reject unknown keys
    components: dict[str, BaseComponent] = {}
    errors: list[dict[str, Any]] = []
    for comp, _ in matches.values():
        if comp.Name in components or any(e.get("name") == comp.Name for e in errors):
            continue
        try:
            components[comp.Name] = BaseComponent(name=comp.Name, custom_properties=custom_properties)
        except ValueError as e:
            errors.append({"name": comp.Name, "error": str(e)})

    modified: dict[str, int] = {}
    for guid, (comp, host) in matches.items():
        component = components.get(comp.Name)
        if component is None:
            continue  # its validation error is already reported
        # Isolate per-component failures so one bad instance does not discard the rest of the batch
        try:
            if _apply_component_attributes(model, component, host, comp):
                modified[comp.Name] = modified.get(comp.Name, 0) + 1
            else:
                errors.append({"name": comp.Name, "guid": guid, "error": "Modify() returned false"})
        except Exception as e:
            logger.exception("Failed to modify component '%s' (%s)", comp.Name, guid)
            errors.append({"name": comp.Name, "guid": guid, "error": str(e)})

    commit_success: bool | None = None
    if modified:
        commit_success = model.commit_changes()
        if not commit_success:
            logger.error("commit_changes() failed after modifying %s components", sum(modified.values()))

    if commit_success is False or (matches and not modified):
        status = "error"
    elif not matches:
        status = "warning"
    elif errors or not_found:
        status = "partial"
    else:
        status = "success"
    logger.info("Modified components: %s, errors: %s, not found: %s", modified, len(errors), not_found)
    result: dict[str, Any] = {
        "status": status,
        "selected_count": len(selected_objects),
        "modified_count": sum(modified.values()),
        "modified": modified,
        "not_found": not_found,
        "errors": errors,
    }
    if commit_success is not None:
        result["commit_success"] = commit_success
    return ToolResult(structured_content=result)
