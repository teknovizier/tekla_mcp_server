"""
Unit tests for Tekla model object wrappers.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available.
"""

import os
import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

import inspect
from typing import Any
from unittest.mock import MagicMock, patch

from tekla_mcp_server.models import NumberingSeries
from tekla_mcp_server.tekla.loader import ArrayList, BaseWeld, Beam, BoltGroup, ContourPoint, Hashtable, Position, Point
from tekla_mcp_server.tekla.wrappers import model_object as model_object_module
from tekla_mcp_server.tekla.wrappers.model_object import (
    EMBEDDED_DETAILS_CLASSES,
    wrap_model_object,
    BoundingBox,
    TeklaAssembly,
    TeklaBoltGroup,
    TeklaContourPlate,
    TeklaModelObject,
    TeklaPart,
    TeklaWeld,
)


created_elements: Any = []


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    """
    Fixture that ensures all Tekla model objects created during
    the test module are deleted after the tests complete.
    """
    yield
    for element in created_elements:
        if element.Identifier.IsValid():
            element.Delete()


def mock_beam(x, y, z, name="TEST_WALL"):
    """Helper for mocking beams."""
    beam = Beam()
    beam.Profile.ProfileString = "3000*200"
    beam.Material.MaterialString = "Concrete_Undefined"
    beam.Class = "1"
    beam.Name = name
    beam.Position.Depth = Position.DepthEnum.FRONT
    beam.StartPoint = Point(x, y, z)
    beam.EndPoint = Point(x + 2000, y, z)
    beam.Insert()
    created_elements.append(beam)
    return beam


@pytest.fixture
def wall1():
    """Returns a TeklaModelObject wrapping a mock beam."""
    return wrap_model_object(mock_beam(0, 0, 0, "TEST_WALL1"))


def test_bolt_count_reads_bolt_positions():
    """bolt_count is the count of actual placed bolts (BoltPositions), type-agnostic."""
    model_object = MagicMock()
    model_object.BoltPositions.Count = 4
    assert TeklaBoltGroup(model_object).bolt_count == 4


BOLT_CATALOG = [{"standard": "7990", "size": 16.0}, {"standard": "7990", "size": 20.0}, {"standard": "-4017_KL8.8", "size": 16.0}]


def _bolt(standard: str = "7990", size: float = 16.0) -> MagicMock:
    """Build a mocked BoltGroup whose Modify succeeds."""
    model_object = MagicMock()
    model_object.BoltStandard = standard
    model_object.BoltSize = size
    model_object.Modify.return_value = True
    return model_object


class TestBoltGroupSetProperties:
    def test_lengths_and_tolerance_are_written(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_cut_length=120, bolt_extra_length=5, bolt_tolerance=3)
        assert changes["errors"] == []
        assert (changes["bolt_cut_length"], changes["bolt_extra_length"], changes["bolt_tolerance"]) == (1, 1, 1)
        assert (model_object.CutLength, model_object.ExtraLength, model_object.Tolerance) == (120.0, 5.0, 3.0)

    def test_size_only_is_checked_against_the_current_standard(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_size=20, bolt_catalog=BOLT_CATALOG)
        assert changes["errors"] == []
        assert changes["bolt_size"] == 1
        assert (model_object.BoltStandard, model_object.BoltSize) == ("7990", 20.0)

    def test_combination_missing_from_catalog_is_not_written(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_standard="-4017_KL8.8", bolt_size=20, bolt_catalog=BOLT_CATALOG)
        assert [e["property"] for e in changes["errors"]] == ["bolt_standard", "bolt_size"]
        assert changes["bolt_standard"] == changes["bolt_size"] == 0
        assert (model_object.BoltStandard, model_object.BoltSize) == ("7990", 16.0)
        model_object.Modify.assert_not_called()

    def test_negative_tolerance_is_rejected(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_tolerance=-1)
        assert changes["bolt_tolerance"] == 0
        assert changes["errors"][0]["property"] == "bolt_tolerance"
        model_object.Modify.assert_not_called()

    def test_bolt_type_is_written(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_type="workshop")
        assert changes["bolt_type"] == 1
        assert model_object.BoltType == BoltGroup.BoltTypeEnum.BOLT_TYPE_WORKSHOP

    def test_invalid_bolt_type_is_rejected(self):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_type="factory")  # type: ignore[arg-type]
        assert changes["bolt_type"] == 0
        assert changes["errors"][0]["property"] == "bolt_type"
        model_object.Modify.assert_not_called()

    def test_failed_modify_is_reported(self):
        model_object = _bolt()
        model_object.Modify.return_value = False
        changes = TeklaBoltGroup(model_object).set_properties(bolt_extra_length=5)
        assert changes["bolt_extra_length"] == 0
        assert changes["errors"] == [{"property": "bolt_extra_length", "reason": "Modify() failed"}]


class TestBoltGroupGetProperties:
    @pytest.fixture
    def props(self) -> dict[str, Any]:
        model_object = _bolt()
        model_object.BoltType = BoltGroup.BoltTypeEnum.BOLT_TYPE_SITE
        model_object.CutLength, model_object.ExtraLength, model_object.Tolerance = 100.0, 5.0, 2.0
        model_object.Bolt = True
        model_object.BoltPositions.Count = 4
        model_object.PartToBeBolted = model_object.PartToBoltTo = None
        with (
            patch.object(TeklaModelObject, "get_properties", return_value={"guid": "B"}),
            patch.object(TeklaBoltGroup, "get_report_property", return_value=50.0),
        ):
            return TeklaBoltGroup(model_object).get_properties()

    def test_reports_bolt_fields(self, props):
        assert props["bolt_standard"] == "7990"
        assert props["bolt_size"] == 16.0
        assert props["bolt_type"] == "site"
        assert (props["bolt_cut_length"], props["bolt_extra_length"], props["bolt_tolerance"]) == (100.0, 5.0, 2.0)
        assert (props["bolt_length"], props["bolt_count"], props["has_bolt"]) == (50.0, 4, True)
        assert props["connected_parts"]["part_to_be_bolted"]["guid"] is None

    def test_every_writable_bolt_property_can_be_read(self, props):
        writable = [name for name in inspect.signature(TeklaBoltGroup.set_properties).parameters if name.startswith("bolt_") and name != "bolt_catalog"]
        assert writable
        assert [name for name in writable if name not in props] == []


class TestWeldGetProperties:
    @pytest.mark.parametrize(
        "around,shop,edge_around,workshop_site",
        [(True, True, "around", "workshop"), (False, False, "edge", "site")],
    )
    def test_reports_weld_fields(self, around, shop, edge_around, workshop_site):
        model_object = MagicMock()
        model_object.TypeAbove, model_object.TypeBelow = BaseWeld.WeldTypeEnum.WELD_TYPE_FILLET, BaseWeld.WeldTypeEnum.WELD_TYPE_NONE
        model_object.PrefixAboveLine, model_object.PrefixBelowLine = "a", None
        model_object.SizeAbove, model_object.SizeBelow = 5.0, 3.0
        model_object.LengthAbove, model_object.LengthBelow = 0.0, 100.0
        model_object.AroundWeld, model_object.ShopWeld = around, shop
        with patch.object(TeklaModelObject, "get_properties", return_value={"guid": "W"}):
            props = TeklaWeld(model_object).get_properties()
        assert props == {
            "guid": "W",
            "weld_type_above": "fillet",
            "weld_prefix_above": "a",
            "weld_size_above": 5.0,
            "weld_length_above": 0.0,
            "weld_type_below": "none",
            "weld_prefix_below": "",
            "weld_size_below": 3.0,
            "weld_length_below": 100.0,
            "weld_edge_around": edge_around,
            "weld_workshop_site": workshop_site,
        }


def _weld() -> MagicMock:
    """Build a mocked weld whose Modify succeeds."""
    model_object = MagicMock()
    model_object.Modify.return_value = True
    return model_object


class TestWeldSetProperties:
    def test_values_are_written(self):
        model_object = _weld()
        changes = TeklaWeld(model_object).set_properties(
            weld_type_above="fillet",
            weld_type_below="None",
            weld_prefix_above="a",
            weld_size_above=5,
            weld_size_below=3,
            weld_length_above=0,
            weld_length_below=100,
            weld_edge_around="around",
            weld_workshop_site="site",
        )
        assert changes["errors"] == []
        assert changes["weld_type_above"] == changes["weld_type_below"] == changes["weld_edge_around"] == changes["weld_workshop_site"] == 1
        assert (model_object.TypeAbove, model_object.TypeBelow) == (BaseWeld.WeldTypeEnum.WELD_TYPE_FILLET, BaseWeld.WeldTypeEnum.WELD_TYPE_NONE)
        assert (model_object.PrefixAboveLine, model_object.SizeAbove, model_object.SizeBelow) == ("a", 5.0, 3.0)
        assert (model_object.LengthAbove, model_object.LengthBelow) == (0.0, 100.0)
        assert (model_object.AroundWeld, model_object.ShopWeld) == (True, False)

    def test_unknown_weld_type_is_rejected(self):
        model_object = _weld()
        changes = TeklaWeld(model_object).set_properties(weld_type_above="zigzag")
        assert changes["weld_type_above"] == 0
        assert changes["errors"] == [{"property": "weld_type_above", "reason": "Unknown weld type 'zigzag'"}]
        model_object.Modify.assert_not_called()

    @pytest.mark.parametrize("size", [-1, float("nan"), float("inf")])
    def test_invalid_size_is_rejected(self, size):
        model_object = _weld()
        changes = TeklaWeld(model_object).set_properties(weld_size_above=size)
        assert changes["weld_size_above"] == 0
        assert changes["errors"][0]["property"] == "weld_size_above"
        model_object.Modify.assert_not_called()

    def test_invalid_flags_are_rejected(self):
        model_object = _weld()
        changes = TeklaWeld(model_object).set_properties(weld_edge_around="corner", weld_workshop_site="yard")  # type: ignore[arg-type]
        assert [e["property"] for e in changes["errors"]] == ["weld_edge_around", "weld_workshop_site"]
        model_object.Modify.assert_not_called()

    def test_failed_modify_is_reported(self):
        model_object = _weld()
        model_object.Modify.return_value = False
        changes = TeklaWeld(model_object).set_properties(weld_size_below=4)
        assert changes["weld_size_below"] == 0
        assert changes["errors"] == [{"property": "weld_size_below", "reason": "Modify() failed"}]

    def test_every_writable_weld_property_can_be_read(self):
        model_object = MagicMock()
        model_object.TypeAbove = model_object.TypeBelow = BaseWeld.WeldTypeEnum.WELD_TYPE_NONE
        with patch.object(TeklaModelObject, "get_properties", return_value={}):
            props = TeklaWeld(model_object).get_properties()
        writable = [name for name in inspect.signature(TeklaWeld.set_properties).parameters if name.startswith("weld_")]
        assert writable
        assert [name for name in writable if name not in props] == []


def test_position_property(wall1):
    """Checks that the position property is correctly retrieved."""
    assert wall1.position is not None


def test_id_property(wall1):
    """Checks that the ID property is an int."""
    assert wall1.guid is not None
    assert isinstance(wall1.id, int)


def test_guid_property(wall1):
    """Checks that the GUID property is a non-null string of length 36."""
    assert wall1.guid is not None
    assert isinstance(wall1.guid, str)
    assert len(wall1.guid) == 36


def test_basic_properties(wall1):
    """Checks that basic properties are correctly retrieved."""
    assert wall1.name == "TEST_WALL1"
    assert wall1.profile == "3000*200"
    assert wall1.material == "Concrete_Undefined"
    assert wall1.finish == ""
    assert wall1.tekla_class == 1


def test_main_part_property(wall1):
    """Checks that the main part of an assembly is a TeklaPart wrapping a Beam."""
    main_part = wall1.get_top_level_assembly().main_part
    assert isinstance(main_part, TeklaPart)
    assert isinstance(main_part.model_object, Beam)


def test_is_embedded_detail(wall1):
    """Checks that a regular beam's assembly is not classified as an embedded detail."""
    assembly = wall1.get_top_level_assembly()
    assert assembly.is_embedded_detail() is False


def test_cog_property(wall1):
    """Checks that the center of gravity (COG) is correctly calculated."""
    cog = wall1.cog
    assert (cog.X, cog.Y, cog.Z) == (1000.0, 0.0, 1500.0)


def test_weight_property(wall1):
    """Checks that the total and rebar weights are correctly returned."""
    total_weight, rebar_weight = wall1.weight
    assert total_weight == pytest.approx(2880.0, abs=0.1)
    assert rebar_weight == 0.0


def test_get_top_level_assembly(wall1):
    """Checks that the top-level assembly is correctly retrieved."""
    assembly = wall1.get_top_level_assembly()
    assert assembly.model_object.Equals(wall1.model_object.GetAssembly())


def test_get_top_level_parts(wall1):
    """Checks that get_top_level_parts returns main part + secondaries as TeklaPart instances."""
    assembly = wall1.get_top_level_assembly()
    parts = assembly.get_top_level_parts()
    assert isinstance(parts, list)
    assert len(parts) >= 1
    for part in parts:
        assert isinstance(part, TeklaPart)


def test_get_all_parts(wall1):
    """Checks that get_all_parts of a single-part assembly returns that part."""
    parts = wall1.get_top_level_assembly().get_all_parts()
    assert [part.guid for part in parts] == [wall1.guid]


def _cut_pair(target_id: int, cutter_id: int, volumes: list[float]) -> tuple[TeklaPart, TeklaPart]:
    """Build a target and cutter part with overlapping boxes and the given VOLUME readings."""
    target, cutter = TeklaPart(MagicMock()), TeklaPart(MagicMock())
    target.model_object.Identifier.ID = target_id
    cutter.model_object.Identifier.ID = cutter_id
    cutter.model_object.Class = "99"
    target.has_spatial_overlap = lambda other: True  # type: ignore[method-assign]
    target.get_report_property = MagicMock(side_effect=volumes)  # type: ignore[method-assign]
    return target, cutter


def test_add_cut_skips_self_cut_by_id():
    """Two distinct proxies of the same model object are detected as a self-cut."""
    target, cutter = _cut_pair(target_id=7, cutter_id=7, volumes=[])
    with patch("tekla_mcp_server.tekla.wrappers.model_object.BooleanPart") as boolean_part:
        assert target.add_cut(cutter) is False
    boolean_part.assert_not_called()


def test_add_cut_removes_ineffective_boolean():
    """A boolean that does not reduce the volume is deleted again and the cutter class is restored."""
    target, cutter = _cut_pair(target_id=1, cutter_id=2, volumes=[100.0, 100.0])
    with patch("tekla_mcp_server.tekla.wrappers.model_object.BooleanPart") as boolean_part:
        boolean_part.return_value.Insert.return_value = True
        assert target.add_cut(cutter) is False
    boolean_part.return_value.Delete.assert_called_once()
    assert cutter.model_object.Class == "99"


def test_add_cut_keeps_effective_boolean():
    """A boolean that reduces the volume is kept, and the cutter class is restored."""
    target, cutter = _cut_pair(target_id=1, cutter_id=2, volumes=[100.0, 80.0])
    with patch("tekla_mcp_server.tekla.wrappers.model_object.BooleanPart") as boolean_part:
        boolean_part.return_value.Insert.return_value = True
        assert target.add_cut(cutter) is True
    boolean_part.return_value.Delete.assert_not_called()
    assert cutter.model_object.Class == "99"


def test_get_all_parts_recurses_into_subassemblies():
    """Checks that get_all_parts collects parts of nested subassemblies and skips non-assembly children."""
    root_part, sub_part, nested_part = MagicMock(spec=TeklaPart), MagicMock(spec=TeklaPart), MagicMock(spec=TeklaPart)
    root, sub, nested = TeklaAssembly(MagicMock()), TeklaAssembly(MagicMock()), TeklaAssembly(MagicMock())
    root.get_top_level_parts = lambda: [root_part]  # type: ignore[method-assign]
    sub.get_top_level_parts = lambda: [sub_part]  # type: ignore[method-assign]
    nested.get_top_level_parts = lambda: [nested_part]  # type: ignore[method-assign]
    children = {id(root.model_object): [sub, MagicMock()], id(sub.model_object): [nested], id(nested.model_object): []}

    def fake_wrap(enumerator):
        # GetSubAssemblies() of each mock returns a distinct child mock, map it back to its owner
        owner = next(a for a in (root, sub, nested) if a.model_object.GetSubAssemblies.return_value is enumerator)
        return iter(children[id(owner.model_object)])

    with patch("tekla_mcp_server.tekla.wrappers.model_object.wrap_model_objects", side_effect=fake_wrap):
        assert root.get_all_parts() == [root_part, sub_part, nested_part]


def test_get_all_parts_excludes_embeds():
    """Checks that include_embeds=False drops embed subassemblies and secondaries of an embedded-detail class."""
    embed_class = next(iter(EMBEDDED_DETAILS_CLASSES))
    layer, embed_secondary, sub_layer = MagicMock(spec=TeklaPart), MagicMock(spec=TeklaPart), MagicMock(spec=TeklaPart)
    layer.tekla_class, embed_secondary.tekla_class, sub_layer.tekla_class = 1, embed_class, 1
    root, layer_sub, embed_sub = TeklaAssembly(MagicMock()), TeklaAssembly(MagicMock()), TeklaAssembly(MagicMock())
    root.get_top_level_parts = lambda: [layer, embed_secondary]  # type: ignore[method-assign]
    root.is_embedded_detail = lambda: False  # type: ignore[method-assign]
    layer_sub.get_top_level_parts = lambda: [sub_layer]  # type: ignore[method-assign]
    layer_sub.is_embedded_detail = lambda: False  # type: ignore[method-assign]
    embed_sub.is_embedded_detail = lambda: True  # type: ignore[method-assign]
    embed_sub.get_top_level_parts = lambda: [MagicMock(spec=TeklaPart)]  # type: ignore[method-assign]

    def fake_wrap(enumerator):
        return iter([layer_sub, embed_sub]) if enumerator is root.model_object.GetSubAssemblies.return_value else iter([])

    with patch("tekla_mcp_server.tekla.wrappers.model_object.wrap_model_objects", side_effect=fake_wrap):
        assert root.get_all_parts(include_embeds=False) == [layer, sub_layer]
        assert len(root.get_all_parts(include_embeds=True)) == 4


def test_get_all_parts_keeps_selected_embed():
    """Checks that an embed assembly asked for directly keeps its embed-class parts, only nested embeds are filtered."""
    embed_class = next(iter(EMBEDDED_DETAILS_CLASSES))
    plate, anchor = MagicMock(spec=TeklaPart), MagicMock(spec=TeklaPart)
    plate.tekla_class, anchor.tekla_class = embed_class, embed_class
    embed = TeklaAssembly(MagicMock())
    embed.get_top_level_parts = lambda: [plate, anchor]  # type: ignore[method-assign]
    embed.is_embedded_detail = lambda: True  # type: ignore[method-assign]

    with patch("tekla_mcp_server.tekla.wrappers.model_object.wrap_model_objects", return_value=iter([])):
        assert embed.get_all_parts(include_embeds=False) == [plate, anchor]


def test_get_report_property_weight_property(wall1):
    """Checks that a report property can be retrieved correctly."""
    assert wall1.get_report_property("WEIGHT") == pytest.approx(2880.0, abs=0.1)


def test_get_report_property_invalid(wall1):
    """Checks that accessing an invalid report property raises KeyError."""
    with pytest.raises(KeyError):
        wall1.get_report_property("INVALID_PROPERTY_NAME")


def test_get_user_property_invalid(wall1):
    """Checks that accessing an invalid user property raises AttributeError."""
    with pytest.raises(AttributeError):
        wall1.get_user_property("InvalidProperty", str)


def test_get_user_property_test_property(wall1):
    """Checks that a user-defined property can be retrieved correctly."""
    wall1.set_user_property("TestProperty", "TestValue")
    assert wall1.get_user_property("TestProperty", str) == "TestValue"


def test_set_user_property_test_property(wall1):
    """Checks that setting a user-defined property returns True on success."""
    assert wall1.set_user_property("TestProperty", "TestValue") is True


def test_get_all_user_properties_empty(wall1):
    """Checks that an empty dictionary is returned when no user-defined properties exist."""
    assert not wall1.get_all_user_properties()


def test_get_all_user_properties_test_property(wall1):
    """Checks that a user-defined property can be retrieved correctly."""
    wall1.set_user_property("TestProperty", "TestValue")
    assert len(wall1.get_all_user_properties()) == 1
    assert wall1.get_all_user_properties()["TestProperty"] == "TestValue"


def test_has_spatial_overlap_no_overlap(wall1):
    """Checks that has_spatial_overlap returns False when there is no overlap."""
    other_beam = mock_beam(10000, 10000, 10000, "TEST_WALL_OTHER")
    other_wall = wrap_model_object(other_beam)
    assert wall1.has_spatial_overlap(other_wall) is False


def test_wrap_model_object_returns_tekla_part(wall1):
    """Checks that wrap_model_object returns TeklaPart for a Beam."""
    wrapped = wrap_model_object(wall1.model_object)
    assert isinstance(wrapped, TeklaPart)


def test_wrap_model_object_returns_none_for_unsupported():
    """Checks that wrap_model_object returns None for unsupported types."""
    from tekla_mcp_server.tekla.wrappers.model_object import wrap_model_object

    mock_obj = MagicMock()
    mock_obj.GetTypeName.return_value = "UnsupportedType"
    result = wrap_model_object(mock_obj)
    assert result is None


def test_wrap_model_objects_generator():
    """Checks that wrap_model_objects yields wrapped objects."""
    from tekla_mcp_server.tekla.wrappers.model_object import wrap_model_objects, TeklaPart

    mock_beam1 = mock_beam(0, 0, 0, "TEST_WALL_GEN1")
    mock_beam2 = mock_beam(5000, 0, 0, "TEST_WALL_GEN2")
    mock_enumerator = [mock_beam1, mock_beam2]
    wrapped_list = list(wrap_model_objects(mock_enumerator))
    assert len(wrapped_list) == 2
    assert all(isinstance(w, TeklaPart) for w in wrapped_list)


def test_part_to_snapshot(wall1):
    """Checks that to_snapshot returns a valid PartSnapshot."""
    snapshot = wall1.to_snapshot()

    assert snapshot.id == wall1.id
    assert snapshot.guid == wall1.guid
    assert snapshot.pos == wall1.position
    assert isinstance(snapshot.report_properties, dict)
    assert isinstance(snapshot.user_properties, dict)
    assert isinstance(snapshot.cutparts, list)
    assert isinstance(snapshot.reinforcements, list)
    assert isinstance(snapshot.welds, list)


def test_part_to_snapshot_serializable(wall1):
    """Checks that PartSnapshot is JSON-serializable."""
    snapshot = wall1.to_snapshot()
    dumped = snapshot.model_dump()
    assert isinstance(dumped, dict)
    json_str = snapshot.model_dump_json()
    assert isinstance(json_str, str)


def test_assembly_to_snapshot(wall1):
    """Checks that assembly to_snapshot returns a valid AssemblySnapshot."""
    assembly = wall1.get_top_level_assembly()
    snapshot = assembly.to_snapshot()

    assert snapshot.id == assembly.id
    assert snapshot.guid == assembly.guid
    assert snapshot.pos == assembly.position
    assert isinstance(snapshot.report_properties, dict)
    assert isinstance(snapshot.user_properties, dict)
    assert snapshot.main_part is not None
    assert isinstance(snapshot.secondaries, list)
    assert isinstance(snapshot.subassemblies, list)


def test_assembly_to_snapshot_main_part(wall1):
    """Checks that assembly snapshot contains main part as PartSnapshot."""
    assembly = wall1.get_top_level_assembly()
    snapshot = assembly.to_snapshot()

    assert snapshot.main_part is not None
    assert snapshot.main_part.id == wall1.id
    assert snapshot.main_part.guid == wall1.guid


def test_assembly_to_snapshot_serializable(wall1):
    """Checks that AssemblySnapshot is JSON-serializable."""
    assembly = wall1.get_top_level_assembly()
    snapshot = assembly.to_snapshot()

    dumped = snapshot.model_dump()
    assert isinstance(dumped, dict)
    json_str = snapshot.model_dump_json()
    assert isinstance(json_str, str)


def test_assembly_set_properties_name(wall1):
    """Checks that assembly name can be changed using set_properties."""
    assembly = wall1.get_top_level_assembly()
    original_name = assembly.name

    changes = assembly.set_properties(name="NEW_ASSEMBLY_NAME")

    assert changes["name"] == 1
    assert assembly.name == "NEW_ASSEMBLY_NAME"

    assembly.set_properties(name=original_name)
    assert assembly.name == original_name


def test_assembly_set_properties_assembly_numbering(wall1):
    """Checks that assembly numbering can be changed using set_properties."""
    assembly = wall1.get_top_level_assembly()
    original_prefix = assembly.assembly_number.prefix
    original_start = assembly.assembly_number.start_number

    changes = assembly.set_properties(assembly_prefix="Z", assembly_start_number=999)

    assert changes["assembly_prefix"] == 1
    assert changes["assembly_start_number"] == 1
    assert assembly.assembly_number.prefix == "Z"
    assert assembly.assembly_number.start_number == 999

    assembly.set_properties(assembly_prefix=original_prefix, assembly_start_number=original_start)
    assert assembly.assembly_number.prefix == original_prefix
    assert assembly.assembly_number.start_number == original_start


def test_part_get_properties(wall1):
    """Checks that TeklaPart.get_properties returns all expected fields."""
    props = wall1.get_properties()

    assert "guid" in props
    assert "name" in props
    assert "position" in props
    assert "profile" in props
    assert "material" in props
    assert "finish" in props
    assert "tekla_class" in props
    assert "part_prefix" in props
    assert "part_start_number" in props
    assert "assembly_prefix" in props
    assert "assembly_start_number" in props
    assert "user_properties" in props
    assert "report_properties" in props

    assert props["name"] == "TEST_WALL1"
    assert props["profile"] == "3000*200"
    assert props["material"] == "Concrete_Undefined"
    assert props["tekla_class"] == 1


def test_part_set_properties_profile(wall1):
    """Checks that TeklaPart profile can be changed using set_properties."""
    original_profile = wall1.profile

    changes = wall1.set_properties(profile="4000*300")
    assert changes["profile"] == 1
    assert wall1.profile == "4000*300"

    wall1.set_properties(profile=original_profile)
    assert wall1.profile == original_profile


def test_part_set_properties_material(wall1):
    """Checks that TeklaPart material can be changed using set_properties."""
    original_material = wall1.material

    # A catalog material, as Tekla's `Modify()` rejects one the catalog does not have
    changes = wall1.set_properties(material="C30/37")
    assert changes["material"] == 1
    assert wall1.material == "C30/37"

    wall1.set_properties(material=original_material)
    assert wall1.material == original_material


def test_part_set_properties_tekla_class(wall1):
    """Checks that TeklaPart class can be changed using set_properties."""
    original_class = wall1.tekla_class

    changes = wall1.set_properties(tekla_class=2)
    assert changes["tekla_class"] == 1
    assert wall1.tekla_class == 2

    wall1.set_properties(tekla_class=original_class)
    assert wall1.tekla_class == original_class


def test_part_set_properties_finish(wall1):
    """Checks that TeklaPart finish can be changed using set_properties."""
    original_finish = wall1.finish

    changes = wall1.set_properties(finish="R")
    assert changes["finish"] == 1
    assert wall1.finish == "R"

    wall1.set_properties(finish=original_finish)
    assert wall1.finish == original_finish


def test_part_set_properties_part_numbering(wall1):
    """Checks that TeklaPart part numbering can be changed using set_properties."""
    original_prefix = wall1.part_number.prefix
    original_start = wall1.part_number.start_number

    changes = wall1.set_properties(part_prefix="X", part_start_number=500)
    assert changes["part_prefix"] == 1
    assert changes["part_start_number"] == 1
    assert wall1.part_number.prefix == "X"
    assert wall1.part_number.start_number == 500

    wall1.set_properties(part_prefix=original_prefix, part_start_number=original_start)
    assert wall1.part_number.prefix == original_prefix
    assert wall1.part_number.start_number == original_start


def test_part_set_properties_assembly_numbering(wall1):
    """Checks that TeklaPart assembly numbering can be changed using set_properties."""
    original_prefix = wall1.assembly_number.prefix
    original_start = wall1.assembly_number.start_number

    changes = wall1.set_properties(assembly_prefix="Y", assembly_start_number=600)
    assert changes["assembly_prefix"] == 1
    assert changes["assembly_start_number"] == 1
    assert wall1.assembly_number.prefix == "Y"
    assert wall1.assembly_number.start_number == 600

    wall1.set_properties(assembly_prefix=original_prefix, assembly_start_number=original_start)
    assert wall1.assembly_number.prefix == original_prefix
    assert wall1.assembly_number.start_number == original_start


def test_part_set_properties_user_properties(wall1):
    """Checks that TeklaPart user properties can be set using set_properties."""
    changes = wall1.set_properties(user_properties={"TestUDA_Part": "PartValue"})
    assert changes["udas"] == 1
    assert wall1.get_user_property("TestUDA_Part", str) == "PartValue"


def test_assembly_set_properties_user_properties(wall1):
    """Checks that TeklaAssembly user properties can be set using set_properties."""
    assembly = wall1.get_top_level_assembly()

    changes = assembly.set_properties(user_properties={"AssemblyUDA": "AssemblyValue"})
    assert changes["udas"] == 1
    assert assembly.get_user_property("AssemblyUDA", str) == "AssemblyValue"


def test_assembly_set_properties_multiple(wall1):
    """Checks that multiple TeklaAssembly properties can be changed at once."""
    assembly = wall1.get_top_level_assembly()
    original_name = assembly.name
    original_prefix = assembly.assembly_number.prefix
    original_start = assembly.assembly_number.start_number

    changes = assembly.set_properties(
        name="MCP_WALL_MULTI_ASSEMBLY_TEST",
        assembly_prefix="MULTI",
        assembly_start_number=999,
    )

    assert changes["name"] == 1
    assert changes["assembly_prefix"] == 1
    assert changes["assembly_start_number"] == 1
    assert assembly.name == "MCP_WALL_MULTI_ASSEMBLY_TEST"
    assert assembly.assembly_number.prefix == "MULTI"
    assert assembly.assembly_number.start_number == 999

    assembly.set_properties(
        name=original_name,
        assembly_prefix=original_prefix,
        assembly_start_number=original_start,
    )


def test_assembly_get_properties(wall1):
    """Checks that TeklaAssembly.get_properties returns correct fields for assembly."""
    assembly = wall1.get_top_level_assembly()
    props = assembly.get_properties()

    assert "guid" in props
    assert "name" in props
    assert "position" in props
    assert "assembly_prefix" in props
    assert "assembly_start_number" in props
    assert "user_properties" in props
    assert "report_properties" in props

    assert "profile" not in props
    assert "material" not in props
    assert "finish" not in props
    assert "tekla_class" not in props


def test_phase_property(wall1):
    """Checks that the phase property returns an integer."""
    phase = wall1.phase
    assert isinstance(phase, int)
    assert phase >= 0


def test_part_get_properties_includes_phase(wall1):
    """Checks that TeklaPart.get_properties includes phase field."""
    props = wall1.get_properties()
    assert "phase" in props
    assert isinstance(props["phase"], int)


def test_assembly_get_properties_includes_phase(wall1):
    """Checks that TeklaAssembly.get_properties includes phase field."""
    assembly = wall1.get_top_level_assembly()
    props = assembly.get_properties()
    assert "phase" in props
    assert isinstance(props["phase"], int)
    assert "part_prefix" not in props
    assert "part_start_number" not in props


def test_part_set_properties_phase(wall1):
    """Checks that TeklaPart phase can be changed using set_properties."""
    original_phase = wall1.phase

    changes = wall1.set_properties(phase=2)
    assert changes["phase"] == 1
    assert wall1.phase == 2

    wall1.set_properties(phase=original_phase)


def test_assembly_set_properties_phase(wall1):
    """Checks that TeklaAssembly phase can be changed using set_properties."""
    assembly = wall1.get_top_level_assembly()
    original_phase = assembly.phase

    changes = assembly.set_properties(phase=3)
    assert changes["phase"] == 1
    assert assembly.phase == 3

    assembly.set_properties(phase=original_phase)


def test_element_type_beam(wall1):
    """Checks that element_type returns the Tekla C# class name 'Beam' for a beam part."""
    assert wall1.element_type == "Beam"


def test_element_type_assembly(wall1):
    """Checks that element_type returns 'Assembly' for an assembly wrapper."""
    assembly = wall1.get_top_level_assembly()
    assert assembly.element_type == "Assembly"


def test_bounding_box_not_none(wall1):
    """Checks that bounding_box returns a BoundingBox instance for a valid part."""
    bb = wall1.bounding_box
    assert bb is not None


def test_bounding_box_axes_ordered(wall1):
    """Checks that min <= max on every axis of the bounding box."""
    bb = wall1.bounding_box
    assert bb.min_x <= bb.max_x
    assert bb.min_y <= bb.max_y
    assert bb.min_z <= bb.max_z


def test_bounding_box_centroid_is_midpoint(wall1):
    """Checks that centroid equals (min+max)/2 on each axis."""
    bb = wall1.bounding_box
    cx, cy, cz = bb.centroid
    assert cx == pytest.approx((bb.min_x + bb.max_x) / 2)
    assert cy == pytest.approx((bb.min_y + bb.max_y) / 2)
    assert cz == pytest.approx((bb.min_z + bb.max_z) / 2)


def test_bounding_box_centroid_matches_geometry(wall1):
    """Checks all three centroid coordinates against the known beam geometry (2000 mm long, 3000 mm tall, 200 mm deep)."""
    bb = wall1.bounding_box
    cx, cy, cz = bb.centroid
    assert cx == pytest.approx(1000.0, abs=1.0)
    assert cy == pytest.approx(0.0, abs=1.0)
    assert cz == pytest.approx(1500.0, abs=1.0)


def test_bounding_box_min_max_coordinates(wall1):
    """Checks explicit min/max coordinates for all axes of the beam placed at origin."""
    bb = wall1.bounding_box
    assert bb.min_x == pytest.approx(0.0, abs=1.0)
    assert bb.max_x == pytest.approx(2000.0, abs=1.0)
    assert bb.min_y == pytest.approx(-100.0, abs=1.0)
    assert bb.max_y == pytest.approx(100.0, abs=1.0)
    assert bb.min_z == pytest.approx(0.0, abs=1.0)
    assert bb.max_z == pytest.approx(3000.0, abs=1.0)


def test_bounding_box_matches_single_property_reads(wall1):
    """The batched read returns the same values as one `get_report_property` call per coordinate."""
    bb = wall1.bounding_box
    for attr, name in zip(("min_x", "max_x", "min_y", "max_y", "min_z", "max_z"), BoundingBox._PROPERTY_NAMES, strict=True):
        assert getattr(bb, attr) == pytest.approx(float(wall1.get_report_property(name)))


def test_bounding_box_none_when_a_coordinate_is_missing():
    """Tekla leaves unreadable properties out of the batch result, which must yield no box."""
    values = Hashtable()
    values["BOUNDING_BOX_MIN_X"] = 0.0
    model_object = MagicMock()
    model_object.GetDoubleReportProperties.return_value = (True, values)
    assert TeklaPart(model_object).bounding_box is None


def test_contour_points_reads_the_contour_arraylist():
    """Tekla returns ContourPoints as an ArrayList, which has no MoveNext() and must be iterated."""
    points = ArrayList()
    for x, y in [(0, 0), (4000, 0), (4000, 3000)]:
        points.Add(ContourPoint(Point(x, y, 0), None))
    slab = MagicMock()
    slab.Contour.ContourPoints = points
    result = TeklaContourPlate(slab).contour_points
    assert [(p.X, p.Y, p.Z) for p in result] == [(0, 0, 0), (4000, 0, 0), (4000, 3000, 0)]


def test_contour_points_empty_contour():
    slab = MagicMock()
    slab.Contour.ContourPoints = ArrayList()
    assert TeklaContourPlate(slab).contour_points == []


class TestRejectedWritesAreRolledBack:
    """A value `Modify()` rejects is restored, so later writes neither resend it nor fail because of it."""

    def test_bolt_standard_is_restored_after_a_failed_modify(self):
        model_object = _bolt()
        model_object.Modify.side_effect = [False, True]
        changes = TeklaBoltGroup(model_object).set_properties(bolt_standard="BAD", bolt_cut_length=50)
        assert [e["property"] for e in changes["errors"]] == ["bolt_standard"]
        assert changes["bolt_cut_length"] == 1
        assert (model_object.BoltStandard, model_object.BoltSize, model_object.CutLength) == ("7990", 16.0, 50.0)

    def test_bolt_value_is_restored_after_an_exception(self):
        model_object = _bolt()
        model_object.Modify.side_effect = [RuntimeError("locked"), True]
        changes = TeklaBoltGroup(model_object).set_properties(bolt_size=20, bolt_tolerance=2)
        assert changes["errors"] == [{"property": "bolt_size", "reason": "locked"}]
        assert (model_object.BoltSize, model_object.Tolerance) == (16.0, 2.0)

    @pytest.mark.parametrize("size", [0, -5, float("nan"), float("inf")])
    def test_invalid_bolt_size_is_rejected_without_a_catalog(self, size):
        model_object = _bolt()
        changes = TeklaBoltGroup(model_object).set_properties(bolt_size=size)
        assert changes["bolt_size"] == 0
        assert changes["errors"][0]["property"] == "bolt_size"
        model_object.Modify.assert_not_called()

    def test_weld_size_is_restored_after_a_failed_modify(self):
        model_object = _weld()
        model_object.SizeAbove = 4.0
        model_object.Modify.side_effect = [False, True]
        changes = TeklaWeld(model_object).set_properties(weld_size_above=99, weld_length_above=100)
        assert changes["errors"] == [{"property": "weld_size_above", "reason": "Modify() failed"}]
        assert (model_object.SizeAbove, model_object.LengthAbove) == (4.0, 100.0)


class TestPhaseWrite:
    """The phase counts as changed only when `Modify()` saved it, and a rejected phase is restored."""

    @pytest.fixture(autouse=True)
    def phase(self):
        with patch.object(model_object_module, "Phase", side_effect=lambda number: f"phase-{number}"):
            yield

    @pytest.mark.parametrize("wrapper,factory", [(TeklaBoltGroup, _bolt), (TeklaWeld, _weld)])
    def test_failed_modify_restores_the_previous_phase(self, wrapper, factory):
        model_object = factory()
        model_object.GetPhase.return_value = (True, "phase-old")
        model_object.SetPhase.return_value = True
        model_object.Modify.return_value = False
        changes = wrapper(model_object).set_properties(phase=7)
        assert changes["phase"] == 0
        assert changes["errors"] == [{"property": "phase", "reason": "Modify() failed"}]
        assert [c.args[0] for c in model_object.SetPhase.call_args_list] == ["phase-7", "phase-old"]

    def test_saved_phase_is_counted(self):
        model_object = _bolt()
        model_object.GetPhase.return_value = (True, "phase-old")
        model_object.SetPhase.return_value = True
        changes = TeklaBoltGroup(model_object).set_properties(phase=7)
        assert (changes["phase"], changes["errors"]) == (1, [])

    def test_rejected_set_phase_is_reported(self):
        model_object = _bolt()
        model_object.GetPhase.return_value = (True, "phase-old")
        model_object.SetPhase.return_value = False
        changes = TeklaBoltGroup(model_object).set_properties(phase=7)
        assert changes["errors"] == [{"property": "phase", "reason": "SetPhase returned False"}]
        model_object.Modify.assert_not_called()


def _part_object(modify: list[bool] | bool = True) -> MagicMock:
    """Build a mocked Part with set values, whose Modify returns `modify` (or each value in turn)."""
    model_object = MagicMock()
    model_object.Name, model_object.Class, model_object.Finish = "OLD", "1", "PAINT"
    model_object.Profile.ProfileString, model_object.Material.MaterialString = "200*200", "C30/37"
    model_object.PartNumber.Prefix, model_object.PartNumber.StartNumber = "P", 1
    model_object.AssemblyNumber.Prefix, model_object.AssemblyNumber.StartNumber = "A", 1
    if isinstance(modify, list):
        model_object.Modify.side_effect = modify
    else:
        model_object.Modify.return_value = modify
    return model_object


class TestPartAndAssemblyWrites:
    """A property counts as changed only when `Modify()` saved it, and a rejected value is restored."""

    def test_saved_values_are_counted(self):
        model_object = _part_object()
        changes = TeklaPart(model_object).set_properties(profile="300*300", part_prefix="Q", assembly_start_number=5)
        assert changes["errors"] == []
        assert (changes["profile"], changes["part_prefix"], changes["assembly_start_number"]) == (1, 1, 1)
        assert (model_object.Profile.ProfileString, model_object.PartNumber.Prefix, model_object.AssemblyNumber.StartNumber) == ("300*300", "Q", 5)

    @pytest.mark.parametrize(
        "key,value,read",
        [
            ("name", "NEW", lambda m: m.Name),
            ("profile", "BAD", lambda m: m.Profile.ProfileString),
            ("material", "BAD", lambda m: m.Material.MaterialString),
            ("tekla_class", 9, lambda m: m.Class),
            ("finish", "NONE", lambda m: m.Finish),
            ("part_prefix", "Z", lambda m: m.PartNumber.Prefix),
            ("part_start_number", 99, lambda m: m.PartNumber.StartNumber),
            ("assembly_prefix", "Z", lambda m: m.AssemblyNumber.Prefix),
            ("assembly_start_number", 99, lambda m: m.AssemblyNumber.StartNumber),
        ],
    )
    def test_failed_modify_is_reported_and_restored(self, key, value, read):
        model_object = _part_object(modify=False)
        before = read(model_object)
        changes = TeklaPart(model_object).set_properties(**{key: value})
        assert changes[key] == 0
        assert changes["errors"] == [{"property": key, "reason": "Modify() failed"}]
        assert read(model_object) == before

    def test_rejected_value_is_not_resent_by_a_later_write(self):
        model_object = _part_object(modify=[False, True])
        changes = TeklaPart(model_object).set_properties(profile="BAD", material="C40/50")
        assert [e["property"] for e in changes["errors"]] == ["profile"]
        assert changes["material"] == 1
        assert (model_object.Profile.ProfileString, model_object.Material.MaterialString) == ("200*200", "C40/50")

    def test_assembly_failed_modify_is_reported_and_restored(self):
        model_object = _part_object(modify=False)
        changes = TeklaAssembly(model_object).set_properties(name="NEW", assembly_prefix="Z")
        assert [e["property"] for e in changes["errors"]] == ["name", "assembly_prefix"]
        assert (changes["name"], changes["assembly_prefix"]) == (0, 0)
        assert (model_object.Name, model_object.AssemblyNumber.Prefix) == ("OLD", "A")


class TestPlacementNumbering:
    """Numbering is set before the insert, so it is saved with the part instead of by a separate `Modify()`."""

    def test_numbering_is_set_before_insert(self):
        model_object = _part_object()
        seen: dict[str, Any] = {}

        def insert() -> bool:
            seen["part"] = (model_object.PartNumber.Prefix, model_object.PartNumber.StartNumber)
            seen["assembly"] = (model_object.AssemblyNumber.Prefix, model_object.AssemblyNumber.StartNumber)
            return True

        model_object.Insert.side_effect = insert
        part = TeklaPart(model_object).finalize_placement(NumberingSeries(prefix="Q", start_number=7), NumberingSeries(prefix="B", start_number=3))
        assert part is not None
        assert seen == {"part": ("Q", 7), "assembly": ("B", 3)}
        model_object.Modify.assert_not_called()

    def test_no_numbering_keeps_the_defaults(self):
        model_object = _part_object()
        model_object.Insert.return_value = True
        TeklaPart(model_object).finalize_placement(None, None)
        assert (model_object.PartNumber.Prefix, model_object.AssemblyNumber.Prefix) == ("P", "A")
        model_object.Modify.assert_not_called()

    def test_failed_insert_returns_none(self):
        model_object = _part_object()
        model_object.Insert.return_value = False
        assert TeklaPart(model_object).finalize_placement(NumberingSeries(prefix="Q", start_number=7), None) is None

    @pytest.mark.parametrize("wrapper,setter", [(TeklaPart, "part_number"), (TeklaPart, "assembly_number"), (TeklaAssembly, "assembly_number")])
    def test_numbering_setter_raises_and_restores_on_failed_modify(self, wrapper, setter):
        model_object = _part_object(modify=False)
        series = model_object.PartNumber if setter == "part_number" else model_object.AssemblyNumber
        before = (series.Prefix, series.StartNumber)
        with pytest.raises(RuntimeError, match="Modify"):
            setattr(wrapper(model_object), setter, NumberingSeries(prefix="Z", start_number=99))
        assert (series.Prefix, series.StartNumber) == before


class TestSetUserPropertyVerification:
    """The wrapper hands the checks to `Uda` and `verify=False` bypasses them."""

    def test_verified_write_goes_through_uda(self):
        raw = MagicMock()
        with patch.object(model_object_module, "Uda") as uda_class:
            uda_class.return_value.write.return_value = True
            assert TeklaModelObject(raw).set_user_property("COMMENT", "x") is True

        uda_class.assert_called_once_with(raw.GetUserProperty, raw.SetUserProperty)
        uda_class.return_value.write.assert_called_once_with("COMMENT", "x")

    def test_check_failure_reaches_the_caller(self):
        with patch.object(model_object_module, "Uda") as uda_class:
            uda_class.return_value.write.side_effect = ValueError("cut")
            with pytest.raises(ValueError, match="cut"):
                TeklaModelObject(MagicMock()).set_user_property("COMMENT", "x")

    def test_unsupported_type_is_refused_first(self):
        with patch.object(model_object_module, "Uda") as uda_class:
            with pytest.raises(TypeError):
                TeklaModelObject(MagicMock()).set_user_property("COMMENT", [1])  # type: ignore[arg-type]
        uda_class.assert_not_called()

    def test_verify_off_writes_directly(self):
        raw = MagicMock()
        raw.SetUserProperty.return_value = True
        with patch.object(model_object_module, "Uda") as uda_class:
            assert TeklaModelObject(raw).set_user_property("N" * 30, "x", verify=False) is True
        uda_class.assert_not_called()
        raw.SetUserProperty.assert_called_once_with("N" * 30, "x")
        raw.GetUserProperty.assert_not_called()
