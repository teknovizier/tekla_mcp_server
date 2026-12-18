"""
Shared fixtures and utilities for functional tests.
"""

import os

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.models import BeamInput, PanelInput, PointInput, StringMatchType
from tekla_mcp_server.tekla.loader import BinaryFilterExpressionCollection, PartFilterExpressions, ObjectFilterExpressions, TeklaStructuresDatabaseTypeEnum, ModelObjectVisualization, ViewHandler
from tekla_mcp_server.tekla.wrappers.model import TeklaModel
from tekla_mcp_server.tekla.filter_builder import add_filter
from tekla_mcp_server.providers.components_provider import put_components
from tekla_mcp_server.providers.drawings_provider import close_drawing, create_drawings, create_section_view, get_drawing_views, get_view_objects, open_drawing
from tekla_mcp_server.providers.modeling_provider import place_panels, place_beams
from tekla_mcp_server.providers.operations_provider import number_modified_objects
from tekla_mcp_server.tekla.utils import get_active_views
from tekla_mcp_server.tekla.wrappers.drawing_handler import TeklaDrawingHandler
from tekla_mcp_server.tekla.wrappers.model_object import wrap_model_object
from tekla_mcp_server.utils import normalize_guid


@pytest.fixture(scope="session", autouse=True)
def init_tekla():
    """Initialize Tekla DLLs once at session start to speed up test execution."""
    from tekla_mcp_server.init import load_dlls

    load_dlls()
    TeklaModel()
    yield


@pytest.fixture(scope="session", autouse=True)
def clear_view_settings():
    """Reset temporary visualization states and redraw views after the test session."""

    yield

    ModelObjectVisualization.ClearAllTemporaryStates()
    for view in get_active_views():
        ViewHandler.RedrawView(view)


def cleanup_mcp_test_objects():
    """Utility function to clean up all MCP test objects by name pattern."""
    model = TeklaModel()

    filter_collection = BinaryFilterExpressionCollection()
    add_filter(filter_collection, ObjectFilterExpressions.Type(), TeklaStructuresDatabaseTypeEnum.PART)
    add_filter(filter_collection, PartFilterExpressions.Name(), "MCP_TEST_", StringMatchType.STARTS_WITH)

    test_objects = model.get_objects_by_filter(filter_collection)

    if test_objects:
        for test_obj in test_objects:
            test_obj.Delete()
        model.commit_changes()


@pytest.fixture(scope="module")
def model_objects():
    """Fixture: Test setup and teardown using place_panels and place_beams."""
    model = TeklaModel()

    panels = [
        PanelInput(start_point=PointInput(x=0, y=0, z=0), end_point=PointInput(x=2000, y=0, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL1"),
        PanelInput(start_point=PointInput(x=0, y=0, z=3020), end_point=PointInput(x=2000, y=0, z=3020), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL2"),
        PanelInput(start_point=PointInput(x=2000, y=0, z=0), end_point=PointInput(x=4000, y=0, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL3"),
        PanelInput(start_point=PointInput(x=2000, y=0, z=3020), end_point=PointInput(x=4000, y=0, z=3020), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL4"),
        PanelInput(start_point=PointInput(x=0, y=0, z=6040), end_point=PointInput(x=2000, y=0, z=6040), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL5"),
        PanelInput(
            start_point=PointInput(x=0, y=0, z=9060), end_point=PointInput(x=2000, y=0, z=9060), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL5"
        ),  # Name must match the previous object for the comparison tool test
        PanelInput(start_point=PointInput(x=0, y=0, z=12080), end_point=PointInput(x=2000, y=0, z=12080), profile="2000*150", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL7"),
        PanelInput(start_point=PointInput(x=0, y=200, z=0), end_point=PointInput(x=2000, y=200, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_WALL8"),
        PanelInput(start_point=PointInput(x=4000, y=0, z=0), end_point=PointInput(x=6000, y=0, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=8, name="MCP_TEST_SW1"),
        # Clash check walls
        PanelInput(start_point=PointInput(x=6000, y=0, z=0), end_point=PointInput(x=8000, y=0, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_CLASH_WALL_A"),
        PanelInput(
            start_point=PointInput(x=6000, y=0, z=2500), end_point=PointInput(x=8000, y=0, z=2500), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_CLASH_WALL_B"
        ),
        PanelInput(
            start_point=PointInput(x=6500, y=0, z=500), end_point=PointInput(x=7500, y=0, z=500), profile="1000*100", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_CLASH_WALL_C"
        ),
    ]

    slabs = [
        BeamInput(
            start_point=PointInput(x=1000, y=0, z=3020), end_point=PointInput(x=1000, y=6000, z=3020), profile="P20(200X1200)", material="Concrete_Undefined", tekla_class=3, name="MCP_TEST_SLAB1"
        ),
    ]

    voids = [
        BeamInput(start_point=PointInput(x=3000, y=0, z=1000), end_point=PointInput(x=3000, y=200, z=1000), profile="D400", material="Concrete_Undefined", tekla_class=0, name="MCP_TEST_VOID_WALL3"),
        BeamInput(
            start_point=PointInput(x=3000, y=0, z=4020), end_point=PointInput(x=3000, y=200, z=4020), profile="D400", material="Concrete_Undefined", tekla_class=555, name="MCP_TEST_VOID_GUID_WALL4"
        ),
        BeamInput(
            start_point=PointInput(x=3000, y=0, z=10000), end_point=PointInput(x=3000, y=200, z=10000), profile="D400", material="Concrete_Undefined", tekla_class=0, name="MCP_TEST_VOID_FLOATING"
        ),
    ]

    result_panels = place_panels(panels=panels)
    result_slabs = place_beams(beams=slabs)
    result_voids = place_beams(beams=voids)

    panel_guids = [r["guid"] for r in result_panels.structured_content["results"]]
    slab_guids = [r["guid"] for r in result_slabs.structured_content["results"]]
    void_guids = [r["guid"] for r in result_voids.structured_content["results"]]

    all_objects = list(model.get_objects_by_guid(panel_guids + slab_guids + void_guids))
    p = all_objects[: len(panel_guids)]
    s = all_objects[len(panel_guids) : len(panel_guids) + len(slab_guids)]
    v = all_objects[len(panel_guids) + len(slab_guids) :]

    yield {
        "model": model,
        "walls": p[:4],
        "test_wall1": p[0],
        "test_wall2": p[1],
        "test_wall3": p[2],
        "test_wall4": p[3],
        "test_wall5": p[4],
        "test_wall6": p[5],
        "test_wall7": p[6],
        "test_wall8": p[7],
        "test_sw1": p[8],
        "test_clash_wall_a": p[9],
        "test_clash_wall_b": p[10],
        "test_clash_wall_c": p[11],
        "test_slab1": s[0],
        "void1": v[0],
        "void2": v[1],
        "void3": v[2],
    }

    cleanup_mcp_test_objects()
    model.commit_changes()


@pytest.fixture(scope="module")
def mcp_test_drawings():
    """
    Fixture: real drawings of new MCP_TEST_ objects, keyed by drawing kind.

    Places two concrete walls with different positions (so each gets its own cast unit drawing)
    carrying mesh reinforcement, and a steel HEA300 beam. Numbers the model, then creates a cast unit
    drawing per wall and a single-part and an assembly drawing for the beam. Fails if any is missing.
    Two more walls are numbered but left without a drawing, one of them with a steel part in its cast unit.
    Numbering covers every modified object of the model, so run it on a model where that is acceptable.
    """
    handler = TeklaDrawingHandler()
    if handler.get_active_drawing() is not None:
        handler.close_active_drawing()
    model = TeklaModel()

    walls = [
        PanelInput(
            start_point=PointInput(x=100000, y=0, z=0), end_point=PointInput(x=102000, y=0, z=0), profile="3000*200", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_DRAWING_WALL1"
        ),
        PanelInput(
            start_point=PointInput(x=100000, y=0, z=4000), end_point=PointInput(x=102000, y=0, z=4000), profile="2000*150", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_DRAWING_WALL2"
        ),
        # Numbered but left without a drawing
        PanelInput(
            start_point=PointInput(x=100000, y=0, z=8000), end_point=PointInput(x=102000, y=0, z=8000), profile="2500*180", material="Concrete_Undefined", tekla_class=1, name="MCP_TEST_DRAWING_WALL3"
        ),
        PanelInput(
            start_point=PointInput(x=100000, y=0, z=12000),
            end_point=PointInput(x=102000, y=0, z=12000),
            profile="1500*120",
            material="Concrete_Undefined",
            tekla_class=1,
            name="MCP_TEST_DRAWING_WALL4",
        ),
    ]
    beam = BeamInput(start_point=PointInput(x=100000, y=5000, z=0), end_point=PointInput(x=106000, y=5000, z=0), profile="HEA300", material="S355J2", tekla_class=100, name="MCP_TEST_DRAWING_BEAM")

    embed = BeamInput(
        start_point=PointInput(x=100500, y=-300, z=8500), end_point=PointInput(x=101000, y=-300, z=8500), profile="HEA300", material="S355J2", tekla_class=100, name="MCP_TEST_DRAWING_EMBED"
    )

    object_guids: list[str] = []
    created_marks: list[str] = []
    try:
        all_wall_guids = [r["guid"] for r in place_panels(panels=walls).structured_content["results"]]
        # Tracked as soon as placed, so a failure further down still removes them
        object_guids += all_wall_guids
        wall_guids, undrawn_wall_guid, undrawn_wall2_guid = all_wall_guids[:2], all_wall_guids[2], all_wall_guids[3]
        beam_guid = place_beams(beams=[beam]).structured_content["results"][0]["guid"]
        embed_guid = place_beams(beams=[embed]).structured_content["results"][0]["guid"]
        object_guids += [beam_guid, embed_guid]

        # The embed becomes a steel part of the third wall's cast unit
        undrawn_wall = next(iter(model.get_objects_by_guid([undrawn_wall_guid])))
        wall_assembly = undrawn_wall.GetAssembly()
        # Adding the steel assembly as a subassembly avoids Tekla's "add steel parts as subassembly" dialog
        embed_assembly = next(iter(model.get_objects_by_guid([embed_guid]))).GetAssembly()
        assert wall_assembly.Add(embed_assembly) and wall_assembly.Modify()
        model.commit_changes()

        # Reinforcement goes in before numbering, so the cast unit drawings contain it
        for wall in model.get_objects_by_guid(wall_guids):
            TeklaModel.select_objects([wall])
            assert put_components(component_name="MeshBars").structured_content["status"] == "success"

        assert number_modified_objects().structured_content["status"] == "success"

        # The beam is its own steel assembly: its part gets a single-part drawing and the assembly an assembly drawing
        beam_part = wrap_model_object(next(iter(model.get_objects_by_guid([beam_guid]))))
        beam_assembly_guid = normalize_guid(beam_part.get_top_level_assembly().guid)
        guids = wall_guids + [beam_guid, beam_assembly_guid]

        sc = create_drawings(guids=guids).structured_content
        # Kept before the check, so drawings a partial result did create are still deleted
        created_marks = [entry["drawing_mark"] for entry in sc.get("created", [])]
        assert sc["status"] == "success", f"create_drawings did not create every drawing: {sc}"
        marks = {(entry["drawing_type"], normalize_guid(entry["guid"])): entry["drawing_mark"] for entry in sc["created"]}

        # The standard settings give a wall one view, so cut a section through it for the view and section tests
        open_drawing(mark=marks[("cast_unit", normalize_guid(wall_guids[0]))])
        front = next(v for v in get_drawing_views().structured_content["views"] if v["view_type"] == "FrontView")
        main_part = next(o["guid"] for o in get_view_objects(view_key=front["view_key"], limit=1000).structured_content["objects"] if o.get("is_main_part"))
        create_section_view(view_key=front["view_key"], part_guid=main_part, cut="vertical")
        close_drawing(save=True)

        yield {
            "cast_unit": marks[("cast_unit", normalize_guid(wall_guids[0]))],
            "cast_unit_spare": marks[("cast_unit", normalize_guid(wall_guids[1]))],
            "single_part": marks[("single_part", normalize_guid(beam_guid))],
            "assembly": marks[("assembly", beam_assembly_guid)],
            "wall_guids": wall_guids,
            "beam_guid": beam_guid,
            "undrawn_wall_guid": undrawn_wall_guid,
            "undrawn_wall2_guid": undrawn_wall2_guid,
            "embed_guid": embed_guid,
        }
    finally:
        # Drawings first, then the objects they were made for. A test may have deleted a drawing already
        try:
            if handler.get_active_drawing() is not None:
                handler.close_active_drawing(save=False)
            found, _ = handler.find_drawings_by_marks(created_marks)
            for drawing in found:
                drawing.delete()
        finally:
            for obj in model.get_objects_by_guid(object_guids):
                obj.Delete()
            model.commit_changes()
