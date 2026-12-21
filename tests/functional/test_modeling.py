"""
Functional tests for modeling_provider.

Tests beam, column, and panel placement operations.
"""

import sys

import pytest

from tekla_mcp_server.providers.modeling_provider import (
    place_beams,
    place_columns,
    place_panels,
    place_slabs,
    delete_elements,
    move_elements,
    copy_elements,
    modify_elements_geometry,
    place_grid,
    create_phase,
    weld_parts,
)
from tekla_mcp_server.providers.selection_provider import select_elements_by_guid
from tekla_mcp_server.models import BeamInput, ColumnInput, ContourPointInsert, ContourPointMove, DisplacementInput, FilterCondition, PanelInput, SlabInput, PointInput, PositionInput, WeldProperties
from tekla_mcp_server.tekla.filter_builder import build_filter_expression
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.wrappers.model_object import resolve_weld_type, wrap_model_object, TeklaAssembly
from tekla_mcp_server.tekla.loader import Beam, BooleanPart, BoltXYList, Chamfer, ContourPlate, Fitting, Point, Polygon, SingleRebar, Vector, Weld


_TEST_PHASE_MIN_NUMBER = 9900


def cleanup_modeling_test_objects():
    """Clean up test objects and phases created by modeling tests."""
    from tekla_mcp_server.models import StringMatchType
    from tekla_mcp_server.tekla.loader import BinaryFilterExpressionCollection, PartFilterExpressions, ObjectFilterExpressions, TeklaStructuresDatabaseTypeEnum
    from tekla_mcp_server.tekla.wrappers.model import TeklaModel
    from tekla_mcp_server.tekla.filter_builder import add_filter

    model = TeklaModel()
    filter_collection = BinaryFilterExpressionCollection()
    add_filter(filter_collection, ObjectFilterExpressions.Type(), TeklaStructuresDatabaseTypeEnum.PART)
    add_filter(filter_collection, PartFilterExpressions.Name(), "MCP_TEST_", StringMatchType.STARTS_WITH)

    test_objects = model.get_objects_by_filter(filter_collection)
    if test_objects:
        for test_obj in test_objects:
            test_obj.Delete()

    phases_to_delete = [p for p in model.get_phases() if p.PhaseNumber >= _TEST_PHASE_MIN_NUMBER or (p.PhaseName or "").startswith("MCP_TEST_")]
    for phase in phases_to_delete:
        phase.Delete()

    model.commit_changes()


@pytest.fixture(autouse=True)
def cleanup_after_test():
    """Cleanup test objects after each test."""
    yield
    cleanup_modeling_test_objects()


@pytest.fixture
def beam_input():
    """Fixture: Basic beam input."""
    return BeamInput(
        start_point=PointInput(x=0, y=0, z=0),
        end_point=PointInput(x=2000, y=0, z=0),
        profile="300*600",
        material="C30/37",
        tekla_class=11,
        name="MCP_TEST_BEAM",
    )


@pytest.fixture
def column_input():
    """Fixture: Basic column input."""
    return ColumnInput(
        base_point=PointInput(x=0, y=0, z=0),
        height=3000,
        profile="400*400",
        material="C30/37",
        tekla_class=10,
        name="MCP_TEST_COLUMN",
    )


@pytest.fixture
def panel_input():
    """Fixture: Basic panel input."""
    return PanelInput(
        start_point=PointInput(x=0, y=0, z=0),
        end_point=PointInput(x=3000, y=0, z=0),
        profile="3000*200",
        material="C30/37",
        tekla_class=1,
        name="MCP_TEST_PANEL",
    )


def test_place_single_beam(beam_input):
    """Tests placing a single beam."""
    result = place_beams(beams=[beam_input])
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1
    assert result.structured_content["total"] == 1


def test_place_multiple_beams():
    """Tests placing multiple beams in one call."""
    beams = [
        BeamInput(
            start_point=PointInput(x=0, y=0, z=3000),
            end_point=PointInput(x=2000, y=0, z=3000),
            profile="300*600",
            material="C30/37",
            tekla_class=11,
            name="MCP_TEST_BEAM_1",
        ),
        BeamInput(
            start_point=PointInput(x=2000, y=0, z=3000),
            end_point=PointInput(x=4000, y=0, z=3000),
            profile="300*600",
            material="C30/37",
            tekla_class=11,
            name="MCP_TEST_BEAM_2",
        ),
    ]
    result = place_beams(beams=beams)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 2


def test_place_beam_with_position():
    """Tests placing a beam with custom position settings."""
    beam = BeamInput(
        start_point=PointInput(x=0, y=0, z=0),
        end_point=PointInput(x=2000, y=0, z=0),
        profile="HEA200",
        material="S235JR",
        tekla_class=100,
        position=PositionInput(plane="LEFT", depth="MIDDLE"),
        name="MCP_TEST_BEAM_POS",
    )
    result = place_beams(beams=[beam])
    assert result.structured_content["success"] is True


def test_place_beam_empty_list():
    """Tests placing with empty list returns error."""
    result = place_beams(beams=[])
    assert result.structured_content["status"] == "error"


def test_place_beam_none_list():
    """Tests placing with None list returns error."""
    result = place_beams(beams=None)
    assert result.structured_content["status"] == "error"


def test_place_single_column(column_input):
    """Tests placing a single column."""
    result = place_columns(columns=[column_input])
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_place_multiple_columns():
    """Tests placing multiple columns in one call."""
    columns = [
        ColumnInput(
            base_point=PointInput(x=0, y=0, z=0),
            height=3000,
            profile="400*400",
            material="C30/37",
            tekla_class=10,
            name="MCP_TEST_COL_1",
        ),
        ColumnInput(
            base_point=PointInput(x=5000, y=0, z=0),
            height=3000,
            profile="400*400",
            material="C30/37",
            tekla_class=10,
            name="MCP_TEST_COL_2",
        ),
    ]
    result = place_columns(columns=columns)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 2


def test_place_column_with_position():
    """Tests placing a column with custom position settings."""
    col = ColumnInput(
        base_point=PointInput(x=0, y=0, z=0),
        height=3000,
        profile="HEA300",
        material="S235JR",
        tekla_class=101,
        position=PositionInput(plane="MIDDLE", depth="MIDDLE"),
        name="MCP_TEST_COLUMN_POS",
    )
    result = place_columns(columns=[col])
    assert result.structured_content["success"] is True


def test_place_column_empty_list():
    """Tests placing columns with empty list returns error."""
    result = place_columns(columns=[])
    assert result.structured_content["status"] == "error"


def test_place_column_none_list():
    """Tests placing columns with None returns error."""
    result = place_columns(columns=None)
    assert result.structured_content["status"] == "error"


def test_place_single_panel(panel_input):
    """Tests placing a single panel."""
    result = place_panels(panels=[panel_input])
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_place_multiple_panels():
    """Tests placing multiple panels in one call."""
    panels = [
        PanelInput(
            start_point=PointInput(x=0, y=0, z=0),
            end_point=PointInput(x=3000, y=0, z=0),
            profile="3000*200",
            material="C30/37",
            tekla_class=1,
            name="MCP_TEST_PANEL_1",
        ),
        PanelInput(
            start_point=PointInput(x=3000, y=0, z=0),
            end_point=PointInput(x=6000, y=0, z=0),
            profile="3000*200",
            material="C30/37",
            tekla_class=1,
            name="MCP_TEST_PANEL_2",
        ),
    ]
    result = place_panels(panels=panels)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 2


def test_place_panel_with_position():
    """Tests placing a panel with custom position settings."""
    panel = PanelInput(
        start_point=PointInput(x=0, y=0, z=0),
        end_point=PointInput(x=3000, y=0, z=0),
        profile="3000*200",
        material="C30/37",
        tekla_class=1,
        position=PositionInput(plane="MIDDLE", depth="FRONT"),
        name="MCP_TEST_PANEL_POS",
    )
    result = place_panels(panels=[panel])
    assert result.structured_content["success"] is True


def test_place_panel_empty_list():
    """Tests placing panels with empty list returns error."""
    result = place_panels(panels=[])
    assert result.structured_content["status"] == "error"


def test_place_panel_none_list():
    """Tests placing panels with None returns error."""
    result = place_panels(panels=None)
    assert result.structured_content["status"] == "error"


def test_delete_elements_no_selection():
    """Tests delete_elements with no GUIDs and no selection returns error."""
    from tekla_mcp_server.tekla.wrappers.model import TeklaModel

    TeklaModel.clear_selection()
    result = delete_elements()
    assert result.structured_content["status"] == "error"


def _place_panel_with_fitting(panel_input: PanelInput) -> tuple[str, str]:
    """
    Place a panel with a fitting across it.

    Args:
        panel_input: Panel to place

    Returns:
        GUIDs of the panel and of its fitting
    """
    result_place = place_panels(panels=[panel_input])
    panel_guid = result_place.structured_content["results"][0]["guid"]
    model = TeklaModel()
    fitting = Fitting()
    fitting.Father = model.get_object_by_guid(panel_guid)
    fitting.Plane.Origin = Point(2500, 0, 0)
    fitting.Plane.AxisX = Vector(0, 1000, 0)
    fitting.Plane.AxisY = Vector(0, 0, 1000)
    assert fitting.Insert()
    model.commit_changes()
    return panel_guid, fitting.Identifier.GUID.ToString()


def test_delete_elements_selected_part(panel_input):
    """Deletes a part selected by GUID."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    select_elements_by_guid(guids=[guid])
    result = delete_elements()
    assert result.structured_content["status"] == "success"
    assert result.structured_content["total_selected"] == 1
    assert result.structured_content["total_deleted"] == 1
    assert result.structured_content["failed_count"] == 0
    assert TeklaModel().get_object_by_guid(guid) is None


def test_delete_elements_fitting(panel_input):
    """Deletes a fitting selected by GUID, the part it belongs to stays in the model."""
    panel_guid, fitting_guid = _place_panel_with_fitting(panel_input)
    select_elements_by_guid(guids=[fitting_guid])
    result = delete_elements()
    assert result.structured_content["status"] == "success"
    assert result.structured_content["total_deleted"] == 1
    model = TeklaModel()
    assert model.get_object_by_guid(fitting_guid) is None
    assert model.get_object_by_guid(panel_guid) is not None


@pytest.mark.parametrize("parent_first", [True, False])
def test_delete_elements_part_with_its_fitting(panel_input, parent_first):
    """A selected part and its fitting are both counted as deleted, whatever their order."""
    panel_guid, fitting_guid = _place_panel_with_fitting(panel_input)
    guids = [panel_guid, fitting_guid] if parent_first else [fitting_guid, panel_guid]
    select_elements_by_guid(guids=guids)
    result = delete_elements()
    assert result.structured_content["status"] == "success"
    assert result.structured_content["total_deleted"] == 2
    assert result.structured_content["failed_count"] == 0


@pytest.fixture
def slab_input():
    """Fixture: Basic slab input."""
    return SlabInput(
        points=[
            PointInput(x=0, y=0, z=0),
            PointInput(x=4000, y=0, z=0),
            PointInput(x=4000, y=3000, z=0),
            PointInput(x=0, y=3000, z=0),
        ],
        profile="200",
        material="C30/37",
        tekla_class=9,
        name="MCP_TEST_SLAB",
    )


def test_place_single_slab(slab_input):
    """Tests placing a single slab."""
    result = place_slabs(slabs=[slab_input])
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1
    assert result.structured_content["total"] == 1


def test_place_multiple_slabs():
    """Tests placing multiple slabs in one call."""
    slabs = [
        SlabInput(
            points=[
                PointInput(x=0, y=0, z=3000),
                PointInput(x=4000, y=0, z=3000),
                PointInput(x=4000, y=3000, z=3000),
                PointInput(x=0, y=3000, z=3000),
            ],
            profile="200",
            material="C30/37",
            tekla_class=9,
            name="MCP_TEST_SLAB_1",
        ),
        SlabInput(
            points=[
                PointInput(x=5000, y=0, z=3000),
                PointInput(x=9000, y=0, z=3000),
                PointInput(x=9000, y=3000, z=3000),
                PointInput(x=5000, y=3000, z=3000),
            ],
            profile="200",
            material="C30/37",
            tekla_class=9,
            name="MCP_TEST_SLAB_2",
        ),
    ]
    result = place_slabs(slabs=slabs)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 2


def test_place_slab_with_position():
    """Tests placing a slab with custom position settings."""
    slab = SlabInput(
        points=[
            PointInput(x=0, y=0, z=0),
            PointInput(x=2000, y=0, z=0),
            PointInput(x=2000, y=2000, z=0),
            PointInput(x=0, y=2000, z=0),
        ],
        profile="150",
        material="C25/30",
        tekla_class=9,
        position=PositionInput(plane="MIDDLE", depth="MIDDLE"),
        name="MCP_TEST_SLAB_POS",
    )
    result = place_slabs(slabs=[slab])
    assert result.structured_content["success"] is True


def test_place_slab_empty_list():
    """Tests placing with empty list returns error."""
    result = place_slabs(slabs=[])
    assert result.structured_content["status"] == "error"


def test_place_slab_none_list():
    """Tests placing with None list returns error."""
    result = place_slabs(slabs=None)
    assert result.structured_content["status"] == "error"


def test_place_slab_less_than_3_points():
    """Tests placing slab with less than 3 points returns validation error."""
    with pytest.raises(Exception):
        SlabInput(
            points=[
                PointInput(x=0, y=0, z=0),
                PointInput(x=2000, y=0, z=0),
            ],
            profile="200",
            material="C30/37",
            tekla_class=9,
            name="MCP_TEST_SLAB_BAD",
        )


def test_move_part(panel_input):
    """Move a panel selected as a part."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    TeklaModel.select_objects([obj])
    result = move_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_copy_part(panel_input):
    """Copy a panel."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    TeklaModel.select_objects([obj])
    result = copy_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_move_assembly(panel_input):
    """Select the assembly instead of the part - _collect_parts must expand it."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    asm = wrap_model_object(obj.GetAssembly())
    assert isinstance(asm, TeklaAssembly)
    TeklaModel.select_objects([asm.model_object])
    result = move_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_copy_assembly(panel_input):
    """Copy via assembly selection."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    asm = wrap_model_object(obj.GetAssembly())
    assert isinstance(asm, TeklaAssembly)
    TeklaModel.select_objects([asm.model_object])
    result = copy_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


def test_move_part_selected_with_its_assembly(panel_input):
    """A part selected together with its own assembly is moved once, not twice."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    start_z = obj.StartPoint.Z
    TeklaModel.select_objects([obj, obj.GetAssembly()])
    result = move_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1
    moved = TeklaModel().get_objects_by_guid([guid])[0]
    assert moved.StartPoint.Z - start_z == pytest.approx(6000.0)


def test_copy_part_selected_with_its_assembly(panel_input):
    """A part selected together with its own assembly is copied once, not twice."""
    result_place = place_panels(panels=[panel_input])
    guid = result_place.structured_content["results"][0]["guid"]
    obj = TeklaModel().get_objects_by_guid([guid])[0]
    TeklaModel.select_objects([obj, obj.GetAssembly()])
    result = copy_elements(dz=6000.0)
    assert result.structured_content["success"] is True
    assert result.structured_content["succeeded"] == 1


@pytest.mark.parametrize("copy", [False, True])
def test_part_selected_with_its_rebar_and_cut_is_handled_once(beam_input, copy):
    """A rebar and a cut selected with their father part go along with it once, not twice."""
    host = TeklaModel().get_objects_by_guid([place_beams(beams=[beam_input]).structured_content["results"][0]["guid"]])[0]
    rebar = SingleRebar()
    rebar.Father = host
    polygon = Polygon()
    for x in (100, 1900):
        polygon.Points.Add(Point(x, 0, -200))
    rebar.Polygon = polygon
    rebar.Name, rebar.Size, rebar.Grade, rebar.Class = "MCP_TEST_BAR", "12", "B500B", 2
    assert rebar.Insert()
    cutter = Beam()
    cutter.StartPoint, cutter.EndPoint = Point(900, 0, -400), Point(1100, 0, -400)
    cutter.Profile.ProfileString, cutter.Class = "200*200", BooleanPart.BooleanOperativeClassName
    assert cutter.Insert()
    cut = BooleanPart()
    cut.Father = host
    cut.SetOperativePart(cutter)
    cut.Type = BooleanPart.BooleanTypeEnum.BOOLEAN_CUT
    assert cut.Insert()
    cutter.Delete()
    TeklaModel().commit_changes()
    rebar_z, cut_z = rebar.Polygon.Points[0].Z, cut.OperativePart.StartPoint.Z

    TeklaModel.select_objects([rebar, cut, host])
    result = (copy_elements if copy else move_elements)(dz=1000.0).structured_content

    assert (result["total"], result["succeeded"]) == (1, 1)
    assert "2 more went along with their parts" in result["message"]
    rebar.Select()
    cut.Select()
    if copy:
        # The original bar and one copy, not a second copy made through the bar itself
        bars = build_filter_expression(FilterCondition(field="rebar.name", op="Is Equal", value="MCP_TEST_BAR"), ["rebar"])
        assert TeklaModel().get_objects_by_filter(bars).GetSize() == 2
    else:
        assert rebar.Polygon.Points[0].Z - rebar_z == pytest.approx(1000.0)
        assert cut.OperativePart.StartPoint.Z - cut_z == pytest.approx(1000.0)


def test_move_assembly_takes_the_bolt_group_joining_its_parts(beam_input):
    """A bolt group joining two parts of a moved assembly moves with them, though Tekla leaves it when they move one by one."""
    main = TeklaModel().get_objects_by_guid([place_beams(beams=[beam_input]).structured_content["results"][0]["guid"]])[0]
    secondary_input = beam_input.model_copy(update={"start_point": PointInput(x=0, y=300, z=0), "end_point": PointInput(x=2000, y=300, z=0)})
    secondary = TeklaModel().get_objects_by_guid([place_beams(beams=[secondary_input]).structured_content["results"][0]["guid"]])[0]
    weld = Weld()
    weld.MainObject, weld.SecondaryObject, weld.ShopWeld = main, secondary, True
    assert weld.Insert()
    bolt = BoltXYList()
    bolt.PartToBoltTo, bolt.PartToBeBolted = main, secondary
    bolt.FirstPosition, bolt.SecondPosition = Point(500, 0, 0), Point(800, 0, 0)
    bolt.AddBoltDistX(0)
    bolt.AddBoltDistY(0)
    bolt.BoltSize, bolt.BoltStandard, bolt.Bolt = 20, "7990", False
    assert bolt.Insert()
    TeklaModel().commit_changes()
    bolt_z = bolt.FirstPosition.Z

    TeklaModel.select_objects([main.GetAssembly()])
    result = move_elements(dz=1000.0).structured_content

    assert (result["total"], result["succeeded"]) == (2, 2)
    bolt.Select()
    assert bolt.FirstPosition.Z - bolt_z == pytest.approx(1000.0)


def test_move_zero_displacement():
    """All-zero displacement must be rejected before touching the model."""
    result = move_elements()
    assert result.structured_content.get("status") == "error"


def test_copy_zero_displacement():
    """All-zero displacement must be rejected before touching the model."""
    result = copy_elements()
    assert result.structured_content.get("status") == "error"


@pytest.fixture
def grid_cleanup():
    """Delete grids created during the test by their GUIDs."""
    guids: list[str] = []
    yield guids
    if guids:
        model = TeklaModel()
        objects = model.get_objects_by_guid(guids)
        for obj in objects:
            obj.Delete()
        model.commit_changes()


def test_place_grid_basic(grid_cleanup):
    """Place a minimal grid with two Z levels, the fewest Tekla shows."""
    result = place_grid(x=[0, 5000, 10000], y=[0, 5000], z=[0, 3000])
    assert result.structured_content["status"] == "success"
    assert "guid" in result.structured_content
    grid_cleanup.append(result.structured_content["guid"])


def test_place_grid_with_name_and_z(grid_cleanup):
    """Place a grid with a name, Z storeys, and axis labels."""
    result = place_grid(
        x=[0, 6000, 12000],
        y=[0, 4000],
        z=[0, 3000, 6000],
        x_labels=["A", "B", "C"],
        y_labels=["1", "2"],
        z_labels=["+0.000", "+3.000", "+6.000"],
        name="MCP_TEST_GRID",
    )
    assert result.structured_content["status"] == "success"
    assert result.structured_content["name"] == "MCP_TEST_GRID"
    grid_cleanup.append(result.structured_content["guid"])


def test_place_grid_requires_two_x_coords():
    """Single X coordinate is rejected by validation."""
    result = place_grid(x=[0], y=[0, 5000], z=[0, 3000])
    assert result.structured_content["status"] == "error"
    assert "X coordinates" in result.structured_content["message"]


def test_place_grid_requires_two_y_coords():
    """Single Y coordinate is rejected by validation."""
    result = place_grid(x=[0, 5000], y=[0], z=[0, 3000])
    assert result.structured_content["status"] == "error"
    assert "Y coordinates" in result.structured_content["message"]


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"z": [0]}, "At least two Z coordinates"),
        ({"x": [0, float("nan")]}, "X coordinates must be finite"),
        ({"x": [0, 5000, 5000]}, "given more than once"),
        ({"x_labels": ["A"]}, "1 X labels given for 2 X coordinates"),
        ({"x_labels": ["A", "B", "C"]}, "3 X labels given for 2 X coordinates"),
        ({"x_labels": ["A 1", "B"]}, "contain whitespace"),
    ],
)
def test_place_grid_rejects_invalid_axes(kwargs, message):
    """Inputs Tekla would store wrongly or not show are rejected before anything is inserted."""
    result = place_grid(**{"x": [0, 5000], "y": [0, 5000], "z": [0, 3000], **kwargs})
    assert result.structured_content["status"] == "error"
    assert message in result.structured_content["message"]


def test_place_grid_keeps_unsorted_coordinates_in_place(grid_cleanup):
    """Unsorted coordinates are valid, Tekla stores them as negative spacings and places each line at its coordinate."""
    result = place_grid(x=[10000, 0, 5000], y=[0, 5000], z=[0, 3000], x_labels=["C", "A", "B"])
    assert result.structured_content["status"] == "success"
    grid_cleanup.append(result.structured_content["guid"])
    grid = TeklaModel().get_objects_by_guid([result.structured_content["guid"]])[0]
    assert (grid.CoordinateX, grid.LabelX) == ("10000 -10000 5000", "C A B")


def test_create_phase_number_only():
    """Creates a phase with number only; verifies return value and model persistence."""
    result = create_phase(phase_number=9901)
    assert result.structured_content["status"] == "success"
    assert result.structured_content["phase_number"] == 9901
    assert result.structured_content["phase_name"] == ""
    existing = {p.PhaseNumber for p in TeklaModel().get_phases()}
    assert 9901 in existing


def test_create_phase_with_name():
    """Creates a phase with number and name; verifies return value and model persistence."""
    result = create_phase(phase_number=9902, name="MCP_TEST_PHASE")
    assert result.structured_content["status"] == "success"
    assert result.structured_content["phase_number"] == 9902
    assert result.structured_content["phase_name"] == "MCP_TEST_PHASE"
    phases = {p.PhaseNumber: p.PhaseName for p in TeklaModel().get_phases()}
    assert 9902 in phases
    assert phases[9902] == "MCP_TEST_PHASE"


def test_create_phase_duplicate_returns_error():
    """Second call with same phase number returns error containing 'already exists'.

    If the first call fails (mcp_handler returns error dict, not raises), the second
    call will also fail but with a different message — the assertion on 'already exists'
    would then fail, surfacing the underlying problem correctly.
    """
    create_phase(phase_number=9903)
    result = create_phase(phase_number=9903)
    assert result.structured_content["status"] == "error"
    assert "already exists" in result.structured_content["message"]


# Work plane handling of the place, move and copy tools ---
# name -> (origin, local X axis, local Y axis), all in global coordinates
_PLANES = {
    "global": ((0, 0, 0), (1, 0, 0), (0, 1, 0)),
    "translated": ((1000, 2000, 500), (1, 0, 0), (0, 1, 0)),
    "rotated_90": ((3000, 1000, 0), (0, 1, 0), (-1, 0, 0)),
    "rotated_45": ((500, -700, 250), (0.7071067811865476, 0.7071067811865476, 0), (-0.7071067811865476, 0.7071067811865476, 0)),
    "vertical": ((200, 4000, 100), (1, 0, 0), (0, 0, 1)),
}

_WORK_PLANES = ["global", "current"]

# Local points of each placed kind, the first one is where the element starts
_PLACE_POINTS = {
    "beam": [(100.0, 200.0, 300.0), (1100.0, 200.0, 300.0)],
    "column": [(100.0, 200.0, 300.0), (100.0, 200.0, 3300.0)],
    "panel": [(100.0, 200.0, 300.0), (3100.0, 200.0, 300.0)],
    "slab": [(100.0, 200.0, 300.0), (2100.0, 200.0, 300.0), (2100.0, 2200.0, 300.0), (100.0, 2200.0, 300.0)],
}
_DISPLACEMENT = (100.0, 200.0, 300.0)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _local_to_global(plane, local):
    """Convert a local point to global coordinates for a _PLANES entry."""
    origin, ax, ay = plane
    az = _cross(ax, ay)
    return tuple(origin[i] + local[0] * ax[i] + local[1] * ay[i] + local[2] * az[i] for i in range(3))


def _global_to_local(plane, point):
    """Convert a global point to the local coordinates of a _PLANES entry."""
    origin, ax, ay = plane
    az = _cross(ax, ay)
    d = tuple(point[i] - origin[i] for i in range(3))
    return tuple(sum(d[i] * axis[i] for i in range(3)) for axis in (ax, ay, az))


def _expected_shift(plane, work_plane, displacement):
    """Return the global displacement that a tool call with the given work_plane must produce."""
    if work_plane == "global":
        return displacement
    moved = _local_to_global(plane, displacement)
    return tuple(moved[i] - plane[0][i] for i in range(3))


def _expected_points(plane, work_plane, local_points):
    """Return the global points a tool call with the given work_plane must produce."""
    return list(local_points) if work_plane == "global" else [_local_to_global(plane, p) for p in local_points]


def _shifted(points, shift):
    return [tuple(c + s for c, s in zip(p, shift)) for p in points]


def _tuple(point):
    return (point.X, point.Y, point.Z)


def _assert_points(got, want):
    """Compare two lists of points with a tolerance of half a millimetre."""
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g == pytest.approx(w, abs=0.5)


def _plane_origin(handler):
    """Return the origin of the current work plane in global coordinates."""
    return _tuple(handler.GetCurrentTransformationPlane().TransformationMatrixToGlobal.Transform(Point(0, 0, 0)))


@pytest.fixture
def set_plane():
    """Fixture: factory that sets a work plane from a _PLANES entry, restoring the global plane afterwards."""
    from tekla_mcp_server.tekla.loader import CoordinateSystem, TransformationPlane

    handler = TeklaModel().model.GetWorkPlaneHandler()

    def _set(plane):
        origin, ax, ay = plane
        handler.SetCurrentTransformationPlane(TransformationPlane(CoordinateSystem(Point(*origin), Vector(*ax), Vector(*ay))))
        assert _plane_origin(handler) == pytest.approx(origin, abs=0.5)
        return handler

    yield _set
    handler.SetCurrentTransformationPlane(TransformationPlane())


def _in_global(handler, read):
    """Run `read` in the global work plane and restore the plane that was set."""
    from tekla_mcp_server.tekla.loader import TransformationPlane

    saved = handler.GetCurrentTransformationPlane()
    try:
        handler.SetCurrentTransformationPlane(TransformationPlane())
        return read()
    finally:
        handler.SetCurrentTransformationPlane(saved)


def _snapshot(handler, obj):
    """Return the defining points of a model object in global coordinates."""

    def read():
        # Re-read the object from the model, a Python-side instance keeps stale data
        obj.Select()
        if isinstance(obj, Beam):
            return [_tuple(obj.StartPoint), _tuple(obj.EndPoint)]
        if isinstance(obj, ContourPlate):
            return [_tuple(p) for p in obj.Contour.ContourPoints]
        if isinstance(obj, SingleRebar):
            return [_tuple(p) for p in obj.Polygon.Points]
        if isinstance(obj, BooleanPart):
            return [_tuple(obj.OperativePart.StartPoint), _tuple(obj.OperativePart.EndPoint)]
        if isinstance(obj, BoltXYList):
            return [_tuple(obj.FirstPosition), _tuple(obj.SecondPosition)]
        raise TypeError(f"Unsupported object {type(obj)}")

    return _in_global(handler, read)


def _snapshots_by_name(handler, name):
    """Return the sorted snapshots of all parts with the given name."""
    from tekla_mcp_server.models import StringMatchType
    from tekla_mcp_server.tekla.loader import BinaryFilterExpressionCollection, PartFilterExpressions, ObjectFilterExpressions, TeklaStructuresDatabaseTypeEnum
    from tekla_mcp_server.tekla.filter_builder import add_filter

    filter_collection = BinaryFilterExpressionCollection()
    add_filter(filter_collection, ObjectFilterExpressions.Type(), TeklaStructuresDatabaseTypeEnum.PART)
    add_filter(filter_collection, PartFilterExpressions.Name(), name, StringMatchType.IS_EQUAL)
    return sorted(_snapshot(handler, obj) for obj in TeklaModel().get_objects_by_filter(filter_collection))


def _point_input(p):
    return PointInput(x=p[0], y=p[1], z=p[2])


def _place(kind, points, work_plane="global"):
    """Place one element of the given kind through its tool and return the tool result."""
    if kind == "beam":
        beam = BeamInput(start_point=_point_input(points[0]), end_point=_point_input(points[1]), profile="300*600", material="C30/37", tekla_class=11, name="MCP_TEST_BEAM")
        return place_beams(beams=[beam], work_plane=work_plane)
    if kind == "column":
        column = ColumnInput(base_point=_point_input(points[0]), height=points[1][2] - points[0][2], profile="400*400", material="C30/37", tekla_class=10, name="MCP_TEST_COLUMN")
        return place_columns(columns=[column], work_plane=work_plane)
    if kind == "panel":
        panel = PanelInput(start_point=_point_input(points[0]), end_point=_point_input(points[1]), profile="3000*200", material="C30/37", tekla_class=1, name="MCP_TEST_PANEL")
        return place_panels(panels=[panel], work_plane=work_plane)
    slab = SlabInput(points=[_point_input(p) for p in points], profile="200", material="C30/37", tekla_class=9, name="MCP_TEST_SLAB")
    return place_slabs(slabs=[slab], work_plane=work_plane)


def _place_in_global(handler, kind, points):
    """Place an element while the global plane is active, whatever plane the test set, and return the Tekla object."""
    result = _in_global(handler, lambda: _place(kind, points)).structured_content
    assert result["success"] is True
    return TeklaModel().get_objects_by_guid([result["results"][0]["guid"]])[0]


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", list(_PLANES))
@pytest.mark.parametrize("kind", list(_PLACE_POINTS))
def test_place_in_each_plane(kind, plane_name, work_plane, set_plane):
    """Every point of a placed element is read in the plane the mode names, and the plane is left as it was."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    result = _place(kind, _PLACE_POINTS[kind], work_plane).structured_content
    assert result["success"] is True
    obj = TeklaModel().get_objects_by_guid([result["results"][0]["guid"]])[0]
    _assert_points(_snapshot(handler, obj), _expected_points(plane, work_plane, _PLACE_POINTS[kind]))
    assert _plane_origin(handler) == pytest.approx(plane[0], abs=0.5)


@pytest.mark.parametrize("copy", [False, True], ids=["move", "copy"])
@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", list(_PLANES))
def test_move_copy_in_each_plane(plane_name, work_plane, copy, set_plane):
    """A displacement on all three axes shifts both ends of the beam by the global or the local vector."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    TeklaModel.select_objects([_place_in_global(handler, "beam", _PLACE_POINTS["beam"])])

    result = (copy_elements if copy else move_elements)(dx=_DISPLACEMENT[0], dy=_DISPLACEMENT[1], dz=_DISPLACEMENT[2], work_plane=work_plane)
    assert result.structured_content["success"] is True
    assert _plane_origin(handler) == pytest.approx(plane[0], abs=0.5)

    moved = _shifted(_PLACE_POINTS["beam"], _expected_shift(plane, work_plane, _DISPLACEMENT))
    snapshots = _snapshots_by_name(handler, "MCP_TEST_BEAM")
    # A copy leaves the original in place, the moved or copied beam is the other one
    expected = sorted([moved, _PLACE_POINTS["beam"]] if copy else [moved])
    assert len(snapshots) == len(expected)
    for got, want in zip(snapshots, expected):
        _assert_points(got, want)


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
def test_move_slab_in_rotated_plane(work_plane, set_plane):
    """All contour points of a slab shift by the same vector in a 45 degree plane."""
    plane = _PLANES["rotated_45"]
    handler = set_plane(plane)
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    TeklaModel.select_objects([obj])

    assert move_elements(dx=_DISPLACEMENT[0], dy=_DISPLACEMENT[1], dz=_DISPLACEMENT[2], work_plane=work_plane).structured_content["success"] is True

    _assert_points(_snapshot(handler, obj), _shifted(_PLACE_POINTS["slab"], _expected_shift(plane, work_plane, _DISPLACEMENT)))


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
def test_move_several_selected_parts_in_rotated_plane(work_plane, set_plane):
    """Every selected part is displaced by the same vector in a 45 degree plane."""
    plane = _PLANES["rotated_45"]
    handler = set_plane(plane)
    originals = [[(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)], [(5000.0, 0.0, 0.0), (7000.0, 0.0, 0.0)]]
    objs = [_place_in_global(handler, "beam", points) for points in originals]
    TeklaModel.select_objects(objs)

    assert move_elements(dx=1000.0, work_plane=work_plane).structured_content["succeeded"] == 2

    shift = _expected_shift(plane, work_plane, (1000.0, 0.0, 0.0))
    for obj, original in zip(objs, originals):
        _assert_points(_snapshot(handler, obj), _shifted(original, shift))


def _add_rebar_and_cut(host):
    """Insert a rebar and a cut on a host beam running from (0, 0, 0) to (2000, 0, 0)."""
    rebar = SingleRebar()
    rebar.Father = host
    polygon = Polygon()
    for x in (100, 1900):
        polygon.Points.Add(Point(x, 0, -200))
    rebar.Polygon = polygon
    rebar.Name, rebar.Size, rebar.Grade, rebar.Class = "MCP_TEST_BAR", "12", "B500B", 2
    assert rebar.Insert()
    cutter = Beam()
    cutter.StartPoint, cutter.EndPoint = Point(900, 0, -400), Point(1100, 0, -400)
    cutter.Profile.ProfileString, cutter.Class = "200*200", BooleanPart.BooleanOperativeClassName
    assert cutter.Insert()
    cut = BooleanPart()
    cut.Father = host
    cut.SetOperativePart(cutter)
    cut.Type = BooleanPart.BooleanTypeEnum.BOOLEAN_CUT
    assert cut.Insert()
    cutter.Delete()
    TeklaModel().commit_changes()
    return rebar, cut


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", ["rotated_45", "vertical"])
def test_carried_rebar_and_cut_in_each_plane(plane_name, work_plane, set_plane):
    """A rebar and a cut selected with their father part go along with it once, shifted by the vector of the work plane."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    host = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    rebar, cut = _in_global(handler, lambda: _add_rebar_and_cut(host))
    objs = {"host": host, "rebar": rebar, "cut": cut}
    before = {name: _snapshot(handler, obj) for name, obj in objs.items()}
    TeklaModel.select_objects([rebar, cut, host])

    result = move_elements(dx=_DISPLACEMENT[0], dy=_DISPLACEMENT[1], dz=_DISPLACEMENT[2], work_plane=work_plane).structured_content

    assert (result["total"], result["succeeded"]) == (1, 1)
    assert "2 more went along with their parts" in result["message"]
    shift = _expected_shift(plane, work_plane, _DISPLACEMENT)
    for name, obj in objs.items():
        _assert_points(_snapshot(handler, obj), _shifted(before[name], shift))


def _add_weld_and_bolt(main, secondary):
    """Weld two parts and bolt them together, with the parts placed along global X."""
    weld = Weld()
    weld.MainObject, weld.SecondaryObject, weld.ShopWeld = main, secondary, True
    assert weld.Insert()
    bolt = BoltXYList()
    bolt.PartToBoltTo, bolt.PartToBeBolted = main, secondary
    bolt.FirstPosition, bolt.SecondPosition = Point(500, 0, 0), Point(800, 0, 0)
    bolt.AddBoltDistX(0)
    bolt.AddBoltDistY(0)
    bolt.BoltSize, bolt.BoltStandard, bolt.Bolt = 20, "7990", False
    assert bolt.Insert()
    TeklaModel().commit_changes()
    return bolt


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", ["rotated_45", "vertical"])
def test_carried_weld_and_joint_bolt_in_each_plane(plane_name, work_plane, set_plane):
    """The bolt group joining two moved parts goes along with them, shifted by the vector of the work plane."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    main = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    secondary = _place_in_global(handler, "beam", [(0.0, 300.0, 0.0), (2000.0, 300.0, 0.0)])
    bolt = _in_global(handler, lambda: _add_weld_and_bolt(main, secondary))
    objs = {"main": main, "secondary": secondary, "bolt": bolt}
    before = {name: _snapshot(handler, obj) for name, obj in objs.items()}
    TeklaModel.select_objects([main.GetAssembly()])

    result = move_elements(dx=_DISPLACEMENT[0], dy=_DISPLACEMENT[1], dz=_DISPLACEMENT[2], work_plane=work_plane).structured_content

    assert (result["total"], result["succeeded"]) == (2, 2)
    shift = _expected_shift(plane, work_plane, _DISPLACEMENT)
    for name, obj in objs.items():
        _assert_points(_snapshot(handler, obj), _shifted(before[name], shift))


def test_plane_restored_when_move_fails(set_plane, monkeypatch):
    """The work plane is restored even when the tool fails inside the global plane block."""
    # The package attribute of the same name is the LocalProvider, so take the module itself
    modeling_provider = sys.modules["tekla_mcp_server.providers.modeling_provider"]

    plane = _PLANES["rotated_45"]
    handler = set_plane(plane)
    TeklaModel.select_objects([_place_in_global(handler, "beam", _PLACE_POINTS["beam"])])

    def boom(_):
        raise RuntimeError("boom")

    monkeypatch.setattr(modeling_provider, "wrap_model_objects", boom)
    result = move_elements(dx=100.0)
    assert result.structured_content["status"] == "error"
    assert _plane_origin(handler) == pytest.approx(plane[0], abs=0.5)


@pytest.mark.parametrize("tool", ["place", "move", "copy"])
def test_unknown_work_plane_is_rejected(tool, set_plane):
    """A work plane other than 'global' or 'current' gives an error and changes nothing."""
    handler = set_plane(_PLANES["translated"])
    obj = _place_in_global(handler, "beam", _PLACE_POINTS["beam"])
    TeklaModel.select_objects([obj])
    before = _snapshot(handler, obj)

    if tool == "place":
        beam = BeamInput(start_point=PointInput(x=0, y=0, z=0), end_point=PointInput(x=1000, y=0, z=0), profile="300*600", material="C30/37", tekla_class=11, name="MCP_TEST_BEAM")
        result = place_beams(beams=[beam], work_plane="local")
    else:
        result = (move_elements if tool == "move" else copy_elements)(dx=100.0, work_plane="local")

    assert result.structured_content["status"] == "error"
    assert "work_plane" in result.structured_content["message"]
    assert _snapshots_by_name(handler, "MCP_TEST_BEAM") == [before]


# Geometry edits of existing parts ---
# Displacements of the start and the end point, in the work plane of the call
_START_SHIFT = (-100.0, 50.0, 25.0)
_END_SHIFT = (200.0, 0.0, 0.0)


def _modify(**kwargs):
    """Call the tool the way MCP does, with the dict arguments validated into their models."""
    for key in ("start", "end"):
        if kwargs.get(key) is not None:
            kwargs[key] = DisplacementInput(**kwargs[key])
    if "move_points" in kwargs:
        kwargs["move_points"] = [ContourPointMove(**m) for m in kwargs["move_points"]]
    if "insert_points" in kwargs:
        kwargs["insert_points"] = [ContourPointInsert(**m) for m in kwargs["insert_points"]]
    return modify_elements_geometry(**kwargs)


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", list(_PLANES))
@pytest.mark.parametrize("kind", ["beam", "column", "panel"])
def test_modify_ends_in_each_plane(kind, plane_name, work_plane, set_plane):
    """Each end is displaced by its own vector, read in the work plane the mode names, and the part keeps its GUID."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    obj = _place_in_global(handler, kind, _PLACE_POINTS[kind])
    guid = obj.Identifier.GUID.ToString()
    TeklaModel.select_objects([obj])

    start = {"dx": _START_SHIFT[0], "dy": _START_SHIFT[1], "dz": _START_SHIFT[2]}
    end = {"dx": _END_SHIFT[0], "dy": _END_SHIFT[1], "dz": _END_SHIFT[2]}
    result = _modify(start=start, end=end, work_plane=work_plane).structured_content

    assert result["success"] is True
    assert result["results"][0]["guid"] == guid
    assert "Points before" in result["results"][0]["message"]
    assert _plane_origin(handler) == pytest.approx(plane[0], abs=0.5)
    first, last = _PLACE_POINTS[kind]
    want = [_shifted([first], _expected_shift(plane, work_plane, _START_SHIFT))[0], _shifted([last], _expected_shift(plane, work_plane, _END_SHIFT))[0]]
    _assert_points(_snapshot(handler, obj), want)


@pytest.mark.parametrize("which", ["start", "end"])
def test_modify_one_end_leaves_the_other(which):
    """Extending one end by a plain number moves only that end, along the member."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([obj])

    # Lengthening the start means moving it the other way along the member
    shift = {"dx": 50.0} if which == "end" else {"dx": -50.0}
    assert _modify(**{which: shift}).structured_content["success"] is True

    want = [(0.0, 0.0, 0.0), (2050.0, 0.0, 0.0)] if which == "end" else [(-50.0, 0.0, 0.0), (2000.0, 0.0, 0.0)]
    _assert_points(_snapshot(handler, obj), want)


def test_shorten_a_column_from_the_top():
    """A negative displacement of the top end of a column shortens it."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "column", [(100.0, 200.0, 0.0), (100.0, 200.0, 3000.0)])
    TeklaModel.select_objects([obj])

    assert _modify(end={"dz": -500.0}).structured_content["success"] is True

    _assert_points(_snapshot(handler, obj), [(100.0, 200.0, 0.0), (100.0, 200.0, 2500.0)])


def test_modified_beam_keeps_its_rebar():
    """A rebar of an extended beam stays attached to it, and its GUID does not change."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    host = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    rebar, _ = _add_rebar_and_cut(host)
    rebar_guid = rebar.Identifier.GUID.ToString()
    TeklaModel.select_objects([host])

    assert _modify(end={"dx": 500.0}).structured_content["success"] is True

    rebar.Select()
    assert rebar.Identifier.GUID.ToString() == rebar_guid
    assert rebar.Father.Identifier.GUID.ToString() == host.Identifier.GUID.ToString()
    _assert_points(_snapshot(handler, host), [(0.0, 0.0, 0.0), (2500.0, 0.0, 0.0)])


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
@pytest.mark.parametrize("plane_name", ["translated", "rotated_45", "vertical"])
def test_move_contour_points_in_each_plane(plane_name, work_plane, set_plane):
    """Moving two neighbouring corners by the same displacement extends the slab edge between them."""
    plane = _PLANES[plane_name]
    handler = set_plane(plane)
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    guid = obj.Identifier.GUID.ToString()
    TeklaModel.select_objects([obj])

    moves = [{"index": 1, "dx": 500.0}, {"index": 2, "dx": 500.0}]
    result = _modify(move_points=moves, work_plane=work_plane).structured_content

    assert result["success"] is True
    assert result["results"][0]["guid"] == guid
    shift = _expected_shift(plane, work_plane, (500.0, 0.0, 0.0))
    want = _PLACE_POINTS["slab"]
    want = [want[0], *_shifted(want[1:3], shift), want[3]]
    _assert_points(_snapshot(handler, obj), want)
    assert _plane_origin(handler) == pytest.approx(plane[0], abs=0.5)


@pytest.mark.parametrize("work_plane", _WORK_PLANES)
def test_insert_and_remove_contour_points(work_plane, set_plane):
    """A point inserted in the work plane notches an edge, and a removed point leaves the others in order."""
    plane = _PLANES["rotated_45"]
    handler = set_plane(plane)
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    TeklaModel.select_objects([obj])
    slab = _PLACE_POINTS["slab"]

    # A point on the slab plane, given in the coordinates of the work plane
    notch_global = (1100.0, 500.0, 300.0)
    x, y, z = notch_global if work_plane == "global" else _global_to_local(plane, notch_global)
    assert _modify(insert_points=[{"after_index": 0, "x": x, "y": y, "z": z}], work_plane=work_plane).structured_content["success"] is True
    _assert_points(_snapshot(handler, obj), [slab[0], notch_global, *slab[1:]])

    TeklaModel.select_objects([obj])
    assert _modify(remove_points=[1], work_plane=work_plane).structured_content["success"] is True
    _assert_points(_snapshot(handler, obj), slab)


def test_move_contour_point_keeps_the_chamfer_of_the_others():
    """A chamfer on a corner that is not edited survives the edit."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    obj.Contour.ContourPoints[2].Chamfer = Chamfer(50.0, 50.0, Chamfer.ChamferTypeEnum.CHAMFER_LINE)
    assert obj.Modify()
    TeklaModel().commit_changes()
    TeklaModel.select_objects([obj])

    assert _modify(move_points=[{"index": 0, "dy": -100.0}]).structured_content["success"] is True

    obj.Select()
    chamfer = obj.Contour.ContourPoints[2].Chamfer
    assert (chamfer.X, chamfer.Y, chamfer.Type) == (50.0, 50.0, Chamfer.ChamferTypeEnum.CHAMFER_LINE)


def test_contour_chamfers_follow_their_points():
    """A moved corner keeps its chamfer, a removed corner takes it along, and an inserted point has none."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    types = [Chamfer.ChamferTypeEnum.CHAMFER_LINE, Chamfer.ChamferTypeEnum.CHAMFER_ROUNDING, Chamfer.ChamferTypeEnum.CHAMFER_ARC, Chamfer.ChamferTypeEnum.CHAMFER_LINE]
    for i, (point, kind) in enumerate(zip(obj.Contour.ContourPoints, types)):
        point.Chamfer = Chamfer(50.0 + 10 * i, 60.0 + 10 * i, kind)
    assert obj.Modify()
    TeklaModel().commit_changes()
    TeklaModel.select_objects([obj])

    # Corner 1 moves, corner 3 goes, a new point comes in after corner 0
    edit = {"move_points": [{"index": 1, "dx": 500.0}], "remove_points": [3], "insert_points": [{"after_index": 0, "x": 1100.0, "y": 500.0, "z": 300.0}]}
    assert _modify(**edit).structured_content["success"] is True

    obj.Select()
    got = [(c.Type, c.X, c.Y) for c in (p.Chamfer for p in obj.Contour.ContourPoints)]
    assert got == [(types[0], 50.0, 60.0), (Chamfer.ChamferTypeEnum.CHAMFER_NONE, 0.0, 0.0), (types[1], 60.0, 70.0), (types[2], 70.0, 80.0)]


def test_modify_geometry_needs_an_edit():
    """A call that names no edit is rejected before touching the model."""
    assert _modify().structured_content["status"] == "error"


@pytest.mark.parametrize("edit", [{"end": {"dx": 0.0}}, {"start": {}, "end": {}}, {"move_points": [], "insert_points": [], "remove_points": []}])
def test_modify_geometry_rejects_an_empty_or_zero_edit(edit):
    """A zero displacement or empty lists are no edit, and the part is not touched."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([obj])

    assert _modify(**edit).structured_content["status"] == "error"
    _assert_points(_snapshot(handler, obj), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])


def test_modify_geometry_rejects_ends_and_contour_in_one_call():
    """A call that mixes an end displacement with a contour edit is refused up front, nothing is edited."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    beam = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    slab = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    TeklaModel.select_objects([beam, slab])

    result = _modify(end={"dx": 100.0}, move_points=[{"index": 1, "dx": 100.0}]).structured_content

    assert result["status"] == "error"
    _assert_points(_snapshot(handler, beam), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    _assert_points(_snapshot(handler, slab), _PLACE_POINTS["slab"])


def test_modify_contour_refuses_several_selected_plates():
    """The indices and inserted points differ per plate, so a contour edit takes one plate at a time."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    first = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    second_points = [(x + 5000.0, y, z) for x, y, z in _PLACE_POINTS["slab"]]
    second = _place_in_global(handler, "slab", second_points)
    TeklaModel.select_objects([first, second])

    result = _modify(insert_points=[{"after_index": 0, "x": 1100.0, "y": 500.0, "z": 300.0}]).structured_content

    assert result["status"] == "error"
    assert "one plate at a time" in result["message"]
    _assert_points(_snapshot(handler, first), _PLACE_POINTS["slab"])
    _assert_points(_snapshot(handler, second), second_points)


def test_modify_geometry_names_an_object_type_it_cannot_edit():
    """A selected weld fails with its type named, and the beams it joins stay as they were."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    main = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    secondary = _place_in_global(handler, "beam", [(0.0, 300.0, 0.0), (2000.0, 300.0, 0.0)])
    weld = Weld()
    weld.MainObject, weld.SecondaryObject, weld.ShopWeld = main, secondary, True
    assert weld.Insert()
    TeklaModel().commit_changes()
    TeklaModel.select_objects([weld])

    result = _modify(end={"dx": 100.0}).structured_content

    assert (result["succeeded"], result["failed"]) == (0, 1)
    assert "Weld cannot be edited" in result["results"][0]["message"]
    _assert_points(_snapshot(handler, main), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])


def test_modify_geometry_reports_what_tekla_stored():
    """The points after the change are read back from the model, not echoed from the request."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([obj])

    message = _modify(end={"dx": 50.0}).structured_content["results"][0]["message"]

    assert "Points before: (0.00, 0.00, 0.00); (2000.00, 0.00, 0.00). After: (0.00, 0.00, 0.00); (2050.00, 0.00, 0.00)" in message


def test_modify_geometry_with_nothing_selected():
    """Without a selection the call reports an error."""
    TeklaModel.select_objects([])
    assert _modify(end={"dx": 10.0}).structured_content["status"] == "error"


@pytest.mark.parametrize("end", [{"dx": -2000.0}, {"dx": -2500.0}], ids=["zero_length", "reversed"])
def test_modify_ends_rejects_a_degenerate_result(end):
    """An end moved onto or past the other one is refused and the beam stays as it was."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([obj])

    result = _modify(end=end).structured_content

    assert (result["succeeded"], result["failed"], result["success"]) == (0, 1, False)
    _assert_points(_snapshot(handler, obj), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])


def test_modify_contour_rejects_a_bad_edit():
    """Removing points down to two, a missing index or a point off the plate plane is refused and the slab stays as it was."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    TeklaModel.select_objects([obj])

    off_plane = {"insert_points": [{"after_index": 0, "x": 1000.0, "y": 300.0, "z": 800.0}]}
    crossing = {"insert_points": [{"after_index": 0, "x": 3000.0, "y": 1000.0, "z": 300.0}]}
    bow_tie = {"move_points": [{"index": 1, "dy": 2000.0}, {"index": 2, "dy": -2000.0}]}
    twice = {"move_points": [{"index": 1, "dx": 10.0}, {"index": 1, "dx": 20.0}]}
    for edit in ({"remove_points": [0, 1]}, {"move_points": [{"index": 9, "dx": 1.0}]}, {"move_points": [{"index": 2, "dz": 300.0}]}, off_plane, crossing, bow_tie, twice):
        result = _modify(**edit).structured_content
        assert (result["succeeded"], result["failed"]) == (0, 1)

    _assert_points(_snapshot(handler, obj), _PLACE_POINTS["slab"])


def test_modify_geometry_reports_each_part_on_its_own():
    """A slab selected with a beam fails on `end` while the beam is still edited."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    beam = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    slab = _place_in_global(handler, "slab", _PLACE_POINTS["slab"])
    TeklaModel.select_objects([beam, slab])

    result = _modify(end={"dx": 100.0}).structured_content

    assert (result["total"], result["succeeded"], result["failed"], result["success"]) == (2, 1, 1, False)
    _assert_points(_snapshot(handler, beam), [(0.0, 0.0, 0.0), (2100.0, 0.0, 0.0)])
    _assert_points(_snapshot(handler, slab), _PLACE_POINTS["slab"])


def test_modify_geometry_refuses_an_assembly():
    """An assembly is not edited, the part has to be selected."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    beam = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([beam.GetAssembly()])

    result = _modify(end={"dx": 100.0}).structured_content

    assert (result["succeeded"], result["failed"]) == (0, 1)
    _assert_points(_snapshot(handler, beam), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])


def test_modify_geometry_rejects_an_invalid_work_plane():
    """An unknown work plane is refused before any part is edited."""
    handler = TeklaModel().model.GetWorkPlaneHandler()
    obj = _place_in_global(handler, "beam", [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])
    TeklaModel.select_objects([obj])

    result = _modify(end={"dx": 100.0}, work_plane="local")

    assert result.structured_content["status"] == "error"
    _assert_points(_snapshot(handler, obj), [(0.0, 0.0, 0.0), (2000.0, 0.0, 0.0)])


def _place_welding_beams(count: int) -> list[str]:
    """Place `count` beams side by side along Y, touching each other, and return their GUIDs."""
    beams = [
        BeamInput(
            start_point=PointInput(x=0, y=index * 300, z=0),
            end_point=PointInput(x=2000, y=index * 300, z=0),
            profile="300*600",
            material="C30/37",
            tekla_class=11,
            name=f"MCP_TEST_WELD_BEAM_{index}",
        )
        for index in range(count)
    ]
    result = place_beams(beams=beams).structured_content
    assert result["succeeded"] == count
    return [r["guid"] for r in result["results"]]


def _welds_of(guid: str) -> list:
    """Return the welds attached to the part with the given GUID."""
    part = TeklaModel().get_objects_by_guid([guid])[0]
    enumerator = part.GetWelds()
    return [enumerator.Current for _ in iter(enumerator.MoveNext, False)]


def _assembly_id(guid: str) -> int:
    """Return the ID of the assembly the part with the given GUID belongs to."""
    return TeklaModel().get_objects_by_guid([guid])[0].GetAssembly().Identifier.ID


def _main_part_guid_of_assembly(guid: str) -> str:
    """Return the GUID of the main part of the assembly the part with the given GUID belongs to."""
    return TeklaModel().get_objects_by_guid([guid])[0].GetAssembly().GetMainPart().Identifier.GUID.ToString().lower()


def test_weld_parts_welds_selected_beams_to_main_part():
    """Each selected beam gets a weld to the main beam and ends up in the main beam's assembly."""
    main_guid, first_guid, second_guid = _place_welding_beams(3)
    select_elements_by_guid(guids=[first_guid, second_guid])

    result = weld_parts(main_part_guid=main_guid).structured_content

    assert result["status"] == "success"
    assert result["welded_count"] == 2
    assert sorted(w["guid"] for w in result["welded"]) == sorted([first_guid, second_guid])
    for guid in (first_guid, second_guid):
        welds = _welds_of(guid)
        assert len(welds) == 1
        assert welds[0].MainObject.Identifier.GUID.ToString().lower() == main_guid.lower()
        assert welds[0].SecondaryObject.Identifier.GUID.ToString().lower() == guid.lower()
        # A workshop weld, as Tekla's own weld command makes
        assert welds[0].ShopWeld is True
        # Tekla combines the parts of a workshop weld into one assembly
        assert _assembly_id(guid) == _assembly_id(main_guid)
    assert _main_part_guid_of_assembly(first_guid) == main_guid.lower()


def test_weld_parts_skips_main_part_selected_with_the_others():
    """The main part in the selection is skipped, the other parts are welded to it."""
    main_guid, other_guid = _place_welding_beams(2)
    select_elements_by_guid(guids=[main_guid, other_guid])

    result = weld_parts(main_part_guid=main_guid).structured_content

    assert result["status"] == "partial"
    assert [w["guid"] for w in result["welded"]] == [other_guid]
    assert [s["reason"] for s in result["skipped"]] == ["is_main_part"]
    assert _welds_of(main_guid) != [] and len(_welds_of(other_guid)) == 1
    assert _assembly_id(other_guid) == _assembly_id(main_guid)


def test_weld_parts_unknown_main_part_is_an_error():
    """A main part GUID that is not in the model is an error."""
    (other_guid,) = _place_welding_beams(1)
    select_elements_by_guid(guids=[other_guid])

    result = weld_parts(main_part_guid="00000000-0000-0000-0000-000000000000").structured_content

    assert result["status"] == "error"
    assert _welds_of(other_guid) == []
    assert TeklaModel().get_objects_by_guid([other_guid])[0].GetAssembly().GetMainPart().Identifier.GUID.ToString().lower() == other_guid.lower()


def test_weld_parts_site_option_makes_site_welds():
    """With `workshop_site="site"` the welds are site welds."""
    main_guid, other_guid = _place_welding_beams(2)
    select_elements_by_guid(guids=[other_guid])

    result = weld_parts(main_part_guid=main_guid, weld=WeldProperties(workshop_site="site")).structured_content

    assert result["status"] == "success"
    assert [weld.ShopWeld for weld in _welds_of(other_guid)] == [False]
    # The parts of a site weld stay in their own assemblies
    assert _assembly_id(other_guid) != _assembly_id(main_guid)


def test_weld_parts_applies_weld_settings():
    """The `weld_*` settings reach every weld, the same way `set_elements_properties` writes them."""
    main_guid, first_guid, second_guid = _place_welding_beams(3)
    select_elements_by_guid(guids=[first_guid, second_guid])

    result = weld_parts(
        main_part_guid=main_guid,
        weld=WeldProperties(type_above="fillet", type_below="none", prefix_above="a", size_above=4.0, length_above=150.0, edge_around="edge"),
    ).structured_content

    assert result["status"] == "success"
    for guid in (first_guid, second_guid):
        (weld,) = _welds_of(guid)
        assert str(weld.TypeAbove).endswith("FILLET")
        assert str(weld.TypeBelow).endswith("NONE")
        assert weld.PrefixAboveLine == "a"
        assert weld.SizeAbove == pytest.approx(4.0)
        assert weld.LengthAbove == pytest.approx(150.0)
        assert weld.AroundWeld is False
        # Settings do not change the workshop default or the assembly Tekla makes for it
        assert weld.ShopWeld is True
        assert _assembly_id(guid) == _assembly_id(main_guid)


def test_weld_parts_unknown_weld_type_makes_no_weld():
    """An unknown weld type is an error before any weld is made."""
    main_guid, other_guid = _place_welding_beams(2)
    select_elements_by_guid(guids=[other_guid])

    result = weld_parts(main_part_guid=main_guid, weld=WeldProperties(type_above="no_such_type")).structured_content

    assert result["status"] == "error"
    assert _welds_of(other_guid) == []


# Weld type names as `get_elements_properties` reports them, the lookup adds the 'WELD_TYPE_' prefix
_WELD_TYPES = [
    "fillet",
    "none",
    "plug",
    "slot",
    "seam",
    "spot",
    "square_groove_square_butt",
    "bevel_groove_single_bevel_butt",
    "partial_penetration_square_groove_plus_fillet",
    "steep_flanked_bevel_groove_single_v_butt",
]


def _weld_selected_beams(secondary_count: int, **settings) -> tuple[dict, str, list[str]]:
    """Place a main beam and `secondary_count` beams, weld the secondaries to it, and return the result, the main GUID and the secondary GUIDs."""
    main_guid, *secondary_guids = _place_welding_beams(secondary_count + 1)
    select_elements_by_guid(guids=secondary_guids)
    weld = WeldProperties(**{key.removeprefix("weld_"): value for key, value in settings.items()})
    return weld_parts(main_part_guid=main_guid, weld=weld).structured_content, main_guid, secondary_guids


@pytest.mark.parametrize("side", ["above", "below"])
@pytest.mark.parametrize("weld_type", _WELD_TYPES)
def test_weld_parts_accepts_every_weld_type(weld_type, side):
    """Each weld type name is accepted on both sides of the weld line and read back from Tekla."""
    result, _, (guid,) = _weld_selected_beams(1, **{f"weld_type_{side}": weld_type})

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert getattr(weld, f"Type{side.capitalize()}") == resolve_weld_type(weld_type)


@pytest.mark.parametrize("side", ["above", "below"])
@pytest.mark.parametrize("size", [0.0, 2.5, 6.0, 12.75])
def test_weld_parts_accepts_weld_sizes(size, side):
    """Weld sizes from 0 to a large fraction of a mm are written on both sides."""
    result, _, (guid,) = _weld_selected_beams(1, **{f"weld_size_{side}": size})

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert getattr(weld, f"Size{side.capitalize()}") == pytest.approx(size)


@pytest.mark.parametrize("side", ["above", "below"])
@pytest.mark.parametrize("length", [0.0, 50.0, 300.0])
def test_weld_parts_accepts_weld_lengths(length, side):
    """Weld lengths are written on both sides, 0 meaning the full length."""
    result, _, (guid,) = _weld_selected_beams(1, **{f"weld_length_{side}": length})

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert getattr(weld, f"Length{side.capitalize()}") == pytest.approx(length)


@pytest.mark.parametrize("side", ["above", "below"])
@pytest.mark.parametrize("prefix", ["a", "s", "z"])
def test_weld_parts_accepts_size_prefixes(prefix, side):
    """Size prefixes are written on both sides."""
    result, _, (guid,) = _weld_selected_beams(1, **{f"weld_prefix_{side}": prefix})

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert getattr(weld, f"Prefix{side.capitalize()}Line") == prefix


@pytest.mark.parametrize("workshop_site", ["workshop", "site"])
@pytest.mark.parametrize("edge_around", ["edge", "around"])
def test_weld_parts_accepts_edge_around_and_workshop_site_in_every_combination(edge_around, workshop_site):
    """Edge or around combined with workshop or site, and Tekla merges the assemblies only for a workshop weld."""
    result, main_guid, (guid,) = _weld_selected_beams(1, weld_edge_around=edge_around, weld_workshop_site=workshop_site)

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert weld.AroundWeld is (edge_around == "around")
    assert weld.ShopWeld is (workshop_site == "workshop")
    assert (_assembly_id(guid) == _assembly_id(main_guid)) is (workshop_site == "workshop")


@pytest.mark.parametrize("secondary_count", [1, 3, 5])
def test_weld_parts_welds_any_number_of_selected_parts_with_the_same_settings(secondary_count):
    """The settings reach every weld whatever the number of selected parts."""
    result, main_guid, secondary_guids = _weld_selected_beams(secondary_count, weld_type_above="fillet", weld_size_above=5.0, weld_length_above=120.0)

    # The beams are stacked along Y, so the farther ones do not touch the main beam and are only warned about
    assert result["status"] in ("success", "warning"), result
    assert result["welded_count"] == secondary_count
    for guid in secondary_guids:
        (weld,) = _welds_of(guid)
        assert (weld.TypeAbove, weld.SizeAbove, weld.LengthAbove) == (resolve_weld_type("fillet"), pytest.approx(5.0), pytest.approx(120.0))
        assert _assembly_id(guid) == _assembly_id(main_guid)


def test_weld_parts_accepts_all_settings_on_both_sides_at_once():
    """Every `weld_*` input given in one call, with different values on the two sides."""
    result, _, (guid,) = _weld_selected_beams(
        1,
        weld_type_above="fillet",
        weld_type_below="plug",
        weld_prefix_above="a",
        weld_prefix_below="s",
        weld_size_above=4.0,
        weld_size_below=8.0,
        weld_length_above=100.0,
        weld_length_below=200.0,
        weld_edge_around="around",
        weld_workshop_site="site",
    )

    assert result["status"] == "success", result
    (weld,) = _welds_of(guid)
    assert (weld.TypeAbove, weld.TypeBelow) == (resolve_weld_type("fillet"), resolve_weld_type("plug"))
    assert (weld.PrefixAboveLine, weld.PrefixBelowLine) == ("a", "s")
    assert (weld.SizeAbove, weld.SizeBelow) == (pytest.approx(4.0), pytest.approx(8.0))
    assert (weld.LengthAbove, weld.LengthBelow) == (pytest.approx(100.0), pytest.approx(200.0))
    assert weld.AroundWeld is True
    assert weld.ShopWeld is False


@pytest.mark.parametrize("settings", [{"weld_type_above": "no_such_type"}, {"weld_type_below": "no_such_type"}, {"weld_type_above": "fillet", "weld_type_below": "bogus"}])
def test_weld_parts_rejects_unknown_weld_types_before_any_weld(settings):
    """An unknown type on either side stops the call, even when the other side is valid, and no weld is made."""
    result, _, secondary_guids = _weld_selected_beams(2, **settings)

    assert result["status"] == "error", result
    assert all(_welds_of(guid) == [] for guid in secondary_guids)


def test_weld_parts_result_names_the_main_and_the_welded_parts():
    """The result carries name, profile and position, so the detailer can check what was welded."""
    result, main_guid, (guid,) = _weld_selected_beams(1)

    assert result["main_part"]["guid"] == main_guid
    assert result["main_part"]["name"] == "MCP_TEST_WELD_BEAM_0"
    assert result["main_part"]["profile"] == "300*600"
    assert (result["welded"][0]["guid"], result["welded"][0]["name"]) == (guid, "MCP_TEST_WELD_BEAM_1")
    assert set(result["welded"][0]) == {"guid", "name", "profile", "position"}


def _assembly_of(main_guid: str, secondary_guid: str):
    """Combine two placed parts into one assembly and return it."""
    model = TeklaModel()
    main, secondary = model.get_objects_by_guid([main_guid])[0], model.get_objects_by_guid([secondary_guid])[0]
    assembly = main.GetAssembly()
    assert assembly.Add(secondary)
    assert assembly.Modify()
    return assembly


def _place_beam_pair_as_assembly() -> tuple[str, str]:
    """Place two beams, combine them into one assembly and return the GUIDs of the main part and of the secondary."""
    main_guid, secondary_guid = _place_welding_beams(2)
    _assembly_of(main_guid, secondary_guid)
    TeklaModel().commit_changes()
    return main_guid, secondary_guid


def test_weld_parts_workshop_weld_merges_the_whole_assembly_of_a_welded_part():
    """Welding one part of a larger assembly by a workshop weld moves the whole assembly into the main part's assembly."""
    target_guid, other_guid = _place_welding_beams(2)
    cast_main_guid, cast_secondary_guid = _place_beam_pair_as_assembly()
    select_elements_by_guid(guids=[cast_secondary_guid])

    result = weld_parts(main_part_guid=target_guid).structured_content

    assert result["status"] == "success", result
    target_assembly = _assembly_id(target_guid)
    # The welded part was a secondary, its assembly's main part comes along
    assert _assembly_id(cast_secondary_guid) == target_assembly
    assert _assembly_id(cast_main_guid) == target_assembly
    assert _assembly_id(other_guid) != target_assembly


def test_weld_parts_site_weld_leaves_the_assembly_of_a_welded_part_alone():
    """A site weld changes no assembly."""
    target_guid, _ = _place_welding_beams(2)
    cast_main_guid, cast_secondary_guid = _place_beam_pair_as_assembly()
    cast_assembly = _assembly_id(cast_main_guid)
    select_elements_by_guid(guids=[cast_secondary_guid])

    result = weld_parts(main_part_guid=target_guid, weld=WeldProperties(workshop_site="site")).structured_content

    assert result["status"] == "success", result
    assert _assembly_id(cast_main_guid) == _assembly_id(cast_secondary_guid) == cast_assembly
    assert _assembly_id(target_guid) != cast_assembly


def test_weld_parts_warns_about_a_part_that_does_not_reach_the_main_part():
    """A weld to a part far from the main part is made anyway, as Tekla does, and reported in `warnings`."""
    main_guid, near_guid = _place_welding_beams(2)
    far_guid = place_beams(
        beams=[BeamInput(start_point=PointInput(x=0, y=20000, z=0), end_point=PointInput(x=2000, y=20000, z=0), profile="300*600", material="C30/37", tekla_class=11, name="MCP_TEST_WELD_FAR")]
    ).structured_content["results"][0]["guid"]

    select_elements_by_guid(guids=[near_guid])
    near = weld_parts(main_part_guid=main_guid).structured_content
    assert near["status"] == "success" and "warnings" not in near

    select_elements_by_guid(guids=[far_guid])
    far = weld_parts(main_part_guid=main_guid).structured_content
    assert far["status"] == "warning" and far["welded_count"] == 1
    assert len(far["warnings"]) == 1 and far_guid in far["warnings"][0]
    assert len(_welds_of(far_guid)) == 1
