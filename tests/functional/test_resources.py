"""
Functional tests for the MCP resources (`tekla://`, `project://`) against a live Tekla model.

Also runs every field and operator of `tekla://filters/fields` through `select_elements_by_filter`,
so a field whose expression Tekla cannot build or evaluate fails here.
"""

import json
import os
from typing import Any

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.filter_fields import FIELDS, OBJECT_TYPES, OPS_BY_KIND
from tekla_mcp_server.models import FilterCondition
from tekla_mcp_server.providers.resources_provider import (
    check_connection_status,
    get_component_list,
    get_component_schema,
    get_context,
    get_context_index,
    get_element_types,
    get_filter_fields,
    get_grid_list,
    get_macro_list,
    get_materials_resource,
    get_phase_list,
    get_rebars_resource,
    get_reference_model_list,
    get_report_template_list,
    get_selection_filter_list,
    get_view_filter_list,
)
from tekla_mcp_server.providers.selection_provider import select_elements_by_filter
from tekla_mcp_server.tekla.loader import Grid, Point
from tekla_mcp_server.tekla.wrappers.model import TeklaModel


def _json(result: Any) -> Any:
    """Return the JSON payload of a resource result."""
    assert result.contents, "The resource returned no content"
    return json.loads(result.contents[0].content)


@pytest.mark.parametrize(
    "resource",
    [
        get_component_list,
        get_materials_resource,
        get_rebars_resource,
        get_macro_list,
        get_report_template_list,
        get_element_types,
        get_selection_filter_list,
        get_view_filter_list,
        get_filter_fields,
        get_phase_list,
        get_grid_list,
        get_reference_model_list,
        check_connection_status,
        get_context_index,
    ],
)
def test_resource_returns_json_without_error(resource):
    """Every resource returns JSON, never the `{"error": ...}` payload of a failure."""
    data = _json(resource())
    assert not (isinstance(data, dict) and "error" in data)


def test_component_list_and_every_schema():
    components = _json(get_component_list())
    assert {"Lifting Anchor", "MeshBars"} <= set(components)
    for key in components.values():
        schema = _json(get_component_schema(key))
        assert set(schema) == {"description", "custom_properties"}


def test_unknown_component_schema_is_empty():
    assert get_component_schema("not_a_component").contents == []


def test_catalogs_list_usable_values():
    materials = {m["name"] for m in _json(get_materials_resource())}
    assert "C30/37" in materials
    rebars = _json(get_rebars_resource())
    assert rebars and all(isinstance(r, dict) for r in rebars)


def test_filter_lists_include_standard():
    assert "standard" in _json(get_selection_filter_list())
    assert "standard" in _json(get_view_filter_list())


def test_element_types_have_filter_names():
    types = _json(get_element_types())
    assert types and all(t["name"] and t["type"] for t in types)


def test_phases_report_the_current_phase():
    data = _json(get_phase_list())
    numbers = [p["phase_number"] for p in data["phases"]]
    assert 1 in numbers
    assert data["current_phase"] in numbers


def test_reference_models_have_their_fields():
    for reference_model in _json(get_reference_model_list())["reference_models"]:
        assert {"guid", "title", "file_name", "revisions"} <= set(reference_model)


def test_connection_status_is_connected():
    assert _json(check_connection_status())["connected"] is True


def test_every_context_file_is_readable():
    for entry in _json(get_context_index()):
        result = get_context(entry["file"])
        assert result.contents and result.contents[0].content


def test_grid_lists_unlabeled_lines():
    """A grid with fewer labels than lines lists every line, the unlabeled ones with a None label."""
    grid = Grid()
    grid.Name = "MCP_TEST_GRID_UNLABELED"
    grid.Origin = Point(48000, 0, 0)
    grid.CoordinateX, grid.LabelX = "0.00 5000.00", "A"
    grid.CoordinateY, grid.LabelY = "0.00 4000.00", "1 2"
    grid.CoordinateZ, grid.LabelZ = "0.00 3000.00", "+0 +3000"
    assert grid.Insert()
    TeklaModel().commit_changes()
    try:
        guid = grid.Identifier.GUID.ToString()
        listed = next(g for g in _json(get_grid_list())["grids"] if g["guid"] == guid)
        assert listed["axes"]["x"] == {"coords": [0.0, 5000.0], "labels": ["A", None]}
        assert listed["axes"]["y"]["labels"] == ["1", "2"]
    finally:
        grid.Delete()
        TeklaModel().commit_changes()


# Values a field kind takes in a condition that matches nothing in a normal model
_VALUE_BY_KIND: dict[str, Any] = {"string": "MCP_TEST_NOTHING", "numeric": 987654}


def _object_types(field: str) -> list[str]:
    """Object type a field's condition is run for. 'assembly', 'object' and 'logical_area' fields apply to parts."""
    category = field.split(".")[0]
    return [category] if category in OBJECT_TYPES and category != "assembly" else ["part"]


def _field_value(field: str) -> Any:
    """A valid value for a field: its first readable word, an element type name, or a value of its kind."""
    spec = FIELDS[field]
    # An object type condition must name the type it runs for, any other type can never match
    if field == "object.type":
        return _object_types(field)[0]
    if spec.values:
        return sorted(spec.values)[0]
    if spec.expanded:
        return next(t["name"] for t in _json(get_element_types()) if t["material"] != "MATERIAL_REINFORCEMENT")
    return _VALUE_BY_KIND[spec.kind]


@pytest.mark.parametrize("field", sorted(FIELDS))
def test_every_filter_field_selects_without_error(field):
    """Every field listed in `tekla://filters/fields` builds a filter Tekla can run."""
    assert field in _json(get_filter_fields())["fields"]
    condition = {"field": field, "op": FIELDS[field].ops[0], "value": _field_value(field)}
    result = select_elements_by_filter(filter=FilterCondition(**condition), object_types=_object_types(field)).structured_content
    assert result["status"] in ("success", "warning"), result


@pytest.mark.parametrize(
    "condition",
    [
        *({"field": "part.name", "op": op, "value": "MCP_TEST_NOTHING"} for op in OPS_BY_KIND["string"]),
        *({"field": "part.class", "op": op, "value": 987654} for op in OPS_BY_KIND["numeric"]),
        *({"attribute": "MCP_TEST_DATE", "type": "date", "op": op, "value": "2026-01-31"} for op in OPS_BY_KIND["date"]),
        *({"attribute": "MCP_TEST_FLAG", "op": op, "value": True} for op in OPS_BY_KIND["boolean"]),
        {"attribute": "MCP_TEST_NUMBER", "op": "Greater Than", "value": 1.5},
        {"attribute": "MCP_TEST_TEXT", "category": "assembly", "op": "Contains", "value": ["A B", "C"]},
    ],
)
def test_every_operator_selects_without_error(condition):
    """Every operator of every kind maps to an expression Tekla can run."""
    result = select_elements_by_filter(filter=FilterCondition(**condition)).structured_content
    assert result["status"] in ("success", "warning"), result
