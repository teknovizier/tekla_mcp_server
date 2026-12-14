"""
Unit tests for Tekla utility functions.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available.
"""

import os
import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from typing import Any
from unittest.mock import MagicMock, patch

from tekla_mcp_server.tekla.loader import Beam, Position, Point
from tekla_mcp_server.tekla import utils as tekla_utils
from tekla_mcp_server.tekla.utils import expand_to_parts, get_available_attribute_files, get_wall_pairs, require_selection_filter, wait_for_macro
from tekla_mcp_server.tekla.wrappers.model_object import TeklaAssembly, TeklaPart, TeklaReinforcement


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


def test_pair_two_matching_walls():
    """Checks pairing of two matching walls."""
    wall1 = mock_beam(0, 0, 0, "TEST_WALL1")
    wall2 = mock_beam(0, 0, 3000, "TEST_WALL2")
    result = get_wall_pairs([wall1, wall2])
    assert result == [(wall1, wall2)]


def test_pair_multiple_walls():
    """Checks pairing of multiple wall pairs."""
    wall1 = mock_beam(0, 0, 0, "TEST_WALL1")
    wall2 = mock_beam(0, 0, 3000, "TEST_WALL2")
    wall3 = mock_beam(5000, 0, 0, "TEST_WALL3")
    wall4 = mock_beam(5000, 0, 3000, "TEST_WALL4")
    result = get_wall_pairs([wall1, wall2, wall3, wall4])
    assert (wall1, wall2) in result
    assert (wall3, wall4) in result
    assert len(result) == 2


def test_less_than_two_elements_raises_error():
    """Checks error for less than two elements."""
    wall1 = mock_beam(0, 0, 0, "TEST_WALL1")
    with pytest.raises(ValueError):
        get_wall_pairs([wall1])


def test_more_than_two_floors_raises_error():
    """Checks error for more than two floors."""
    wall1 = mock_beam(0, 0, 0, "TEST_WALL1")
    wall2 = mock_beam(0, 0, 3000, "TEST_WALL2")
    wall3 = mock_beam(0, 0, 6000, "TEST_WALL3")
    with pytest.raises(ValueError):
        get_wall_pairs([wall1, wall2, wall3])


def test_z_coordinate_mismatch_raises_error():
    """Checks error for Z coordinate mismatch."""
    wall = mock_beam(0, 0, 0, "TEST_WALL")
    wall.EndPoint.Z = 100  # mismatch
    with pytest.raises(ValueError):
        get_wall_pairs([wall, wall])


def test_non_beam_objects_are_ignored():
    """Checks that non-beam objects are ignored."""
    wall1 = mock_beam(0, 0, 0, "TEST_WALL1")
    wall2 = mock_beam(0, 0, 3000, "TEST_WALL2")
    not_beam = object()
    result = get_wall_pairs([wall1, wall2, not_beam])
    assert result == [(wall1, wall2)]


def _mock_part(guid: str) -> MagicMock:
    """Helper for a mocked TeklaPart with a fixed GUID."""
    part = MagicMock(spec=TeklaPart)
    part.guid = guid
    return part


def test_expand_to_parts_replaces_assembly_with_its_parts():
    """An assembly is replaced by all its parts."""
    inner, insulation, outer = _mock_part("inner"), _mock_part("insulation"), _mock_part("outer")
    assembly = MagicMock(spec=TeklaAssembly)
    assembly.get_all_parts.return_value = [inner, insulation, outer]
    assert expand_to_parts([assembly]) == ([inner, insulation, outer], [])


@pytest.mark.parametrize("include_embeds", [True, False])
def test_expand_to_parts_passes_include_embeds(include_embeds):
    """The embed filter is passed to the assembly expansion."""
    assembly = MagicMock(spec=TeklaAssembly)
    assembly.get_all_parts.return_value = []
    expand_to_parts([assembly], include_embeds=include_embeds)
    assembly.get_all_parts.assert_called_once_with(include_embeds)


def test_expand_to_parts_reports_skipped_objects():
    """Reinforcement and other non-part objects are dropped and reported with their GUID."""
    part = _mock_part("part")
    rebar = MagicMock(spec=TeklaReinforcement)
    rebar.guid = "rebar"
    parts, skipped = expand_to_parts([rebar, part])
    assert parts == [part]
    assert [s["guid"] for s in skipped] == ["rebar"]


def test_expand_to_parts_deduplicates_by_guid():
    """A part selected directly and through its assembly is returned once, in first-seen order."""
    main, secondary = _mock_part("main"), _mock_part("secondary")
    assembly = MagicMock(spec=TeklaAssembly)
    assembly.get_all_parts.return_value = [main, secondary]
    assert expand_to_parts([secondary, assembly]) == ([secondary, main], [])


def test_expand_to_parts_empty():
    """No objects give no parts."""
    assert expand_to_parts([]) == ([], [])


def test_wait_for_macro_polls_until_finished():
    """wait_for_macro returns only once IsMacroRunning() reports False."""
    with patch("tekla_mcp_server.tekla.utils.Operation") as operation, patch("tekla_mcp_server.tekla.utils.time.sleep") as sleep:
        operation.IsMacroRunning.side_effect = [True, True, False]
        wait_for_macro("MCP_TEST.cs")
    assert operation.IsMacroRunning.call_count == 3
    assert sleep.call_count == 2


def test_wait_for_macro_raises_when_the_macro_never_finishes():
    """A macro that keeps running past the timeout raises and names the macro and the wait."""
    with (
        patch("tekla_mcp_server.tekla.utils.Operation") as operation,
        patch("tekla_mcp_server.tekla.utils.time.sleep"),
        patch("tekla_mcp_server.tekla.utils.time.monotonic", side_effect=[0.0, 1.0, 2.0, 3.0, 4.0]),
    ):
        operation.IsMacroRunning.return_value = True
        with pytest.raises(RuntimeError, match=r"MCP_TEST\.cs.*within 3 s.*may still be running"):
            wait_for_macro("MCP_TEST.cs", timeout=3.0)


def test_wait_for_macro_uses_the_configured_timeout_by_default():
    """Without a `timeout` argument the `macros.timeout` setting decides how long to wait."""
    with (
        patch("tekla_mcp_server.tekla.utils.Operation") as operation,
        patch("tekla_mcp_server.tekla.utils.time.sleep"),
        patch("tekla_mcp_server.tekla.utils.time.monotonic", side_effect=[0.0, 1.0, 2.0]),
        patch("tekla_mcp_server.tekla.utils.get_macro_timeout", return_value=2.0),
    ):
        operation.IsMacroRunning.return_value = True
        with pytest.raises(RuntimeError, match=r"within 2 s"):
            wait_for_macro("MCP_TEST.cs")


def test_wait_for_macro_returns_at_once_when_no_macro_runs():
    """No running macro means no sleep and no error."""
    with patch("tekla_mcp_server.tekla.utils.Operation") as operation, patch("tekla_mcp_server.tekla.utils.time.sleep") as sleep:
        operation.IsMacroRunning.return_value = False
        wait_for_macro("MCP_TEST.cs")
    sleep.assert_not_called()


def _model_with_filters(tmp_path, name: str, filters: list[str]) -> str:
    """Create a model folder whose attributes hold the given selection filters."""
    attributes = tmp_path / name / "attributes"
    attributes.mkdir(parents=True)
    for filter_name in filters:
        (attributes / f"{filter_name}.SObjGrp").write_text("", encoding="utf-8")
    return str(tmp_path / name)


@pytest.fixture
def attribute_folders():
    """Patch the advanced options to no firm or project folder, and start with an empty cache."""
    tekla_utils._attribute_files.cache_clear()
    # The .NET class is read-only, so the module's name for it is replaced
    with patch.object(tekla_utils, "TeklaStructuresSettings") as settings:
        settings.GetAdvancedOption.return_value = (True, "")
        yield
    tekla_utils._attribute_files.cache_clear()


def test_attribute_files_follow_the_open_model(tmp_path, attribute_folders):
    """After another model is opened, its own filters are listed, not the previous model's."""
    first = _model_with_filters(tmp_path, "first", ["TEST_TEMP"])
    second = _model_with_filters(tmp_path, "second", ["OTHER"])
    with patch.object(tekla_utils, "TeklaModel") as model:
        model.return_value.model_path = first
        assert get_available_attribute_files(".SObjGrp") == ["TEST_TEMP"]
        model.return_value.model_path = second
        assert get_available_attribute_files(".SObjGrp") == ["OTHER"]


def test_require_selection_filter_finds_a_filter_saved_after_the_first_scan(tmp_path, attribute_folders):
    """A filter saved in Tekla after the list was cached is still accepted."""
    model_path = _model_with_filters(tmp_path, "model", ["OLD"])
    with patch.object(tekla_utils, "TeklaModel") as model:
        model.return_value.model_path = model_path
        require_selection_filter("OLD")
        (tmp_path / "model" / "attributes" / "NEW.SObjGrp").write_text("", encoding="utf-8")
        require_selection_filter("NEW")
        with pytest.raises(ValueError, match="MISSING"):
            require_selection_filter("MISSING")


class TestOrientedBoxMissingGlobalSolid:
    """A part whose second solid read fails still gets the box from its own coordinate system."""

    def _part(self, solids: list[Any]) -> MagicMock:
        part = MagicMock()
        cs = part.model_object.GetCoordinateSystem.return_value
        for axis, (x, y, z) in (("Origin", (0, 0, 0)), ("AxisX", (1, 0, 0)), ("AxisY", (0, 1, 0))):
            vector = getattr(cs, axis)
            vector.X, vector.Y, vector.Z = x, y, z
        part.get_solid.side_effect = solids
        return part

    def _solid(self, maximum: tuple[float, float, float]) -> MagicMock:
        solid = MagicMock()
        solid.MinimumPoint.X = solid.MinimumPoint.Y = solid.MinimumPoint.Z = 0.0
        solid.MaximumPoint.X, solid.MaximumPoint.Y, solid.MaximumPoint.Z = maximum
        return solid

    def test_falls_back_to_the_own_box(self):
        handler = MagicMock()
        with patch.object(tekla_utils, "TransformationPlane"):
            box = tekla_utils.get_oriented_box(self._part([self._solid((100.0, 200.0, 300.0)), None]), handler)
        assert box is not None
        assert list(box.half) == [50.0, 100.0, 150.0]
        # The global plane is set again after reading the part's own solid
        assert handler.SetCurrentTransformationPlane.call_count == 2

    def test_no_own_solid_gives_none(self):
        with patch.object(tekla_utils, "TransformationPlane"):
            assert tekla_utils.get_oriented_box(self._part([None]), MagicMock()) is None


class TestFindCatalogComponent:
    """Components are looked up in Tekla's catalog by name in any case, and the catalog's spelling is returned."""

    def _catalog(self, names: list[str], connected: bool = True) -> MagicMock:
        items = iter(MagicMock(Name=name) for name in names)
        enumerator = MagicMock()

        def move_next() -> bool:
            enumerator.Current = next(items, None)
            return enumerator.Current is not None

        enumerator.MoveNext.side_effect = move_next
        catalog = MagicMock()
        catalog.GetConnectionStatus.return_value = connected
        catalog.GetComponentItems.return_value = enumerator
        return catalog

    def test_name_in_any_case_returns_the_catalog_spelling(self):
        with patch.object(tekla_utils, "CatalogHandler", return_value=self._catalog(["MeshBars", "WALL_TOP_JOINT"])):
            assert tekla_utils.find_catalog_component(" wall_top_joint ") == "WALL_TOP_JOINT"

    def test_missing_name_returns_none(self):
        with patch.object(tekla_utils, "CatalogHandler", return_value=self._catalog(["MeshBars"])):
            assert tekla_utils.find_catalog_component("NonExistentComponent") is None

    def test_unavailable_catalog_raises(self):
        with patch.object(tekla_utils, "CatalogHandler", return_value=self._catalog([], connected=False)):
            with pytest.raises(ConnectionError, match="component catalog is unavailable"):
                tekla_utils.find_catalog_component("MeshBars")


class TestTryInsert:
    """Tests for `_try_insert` and its `InsertReport`."""

    @staticmethod
    def _comp(inserted: bool, children: Any, guid: str = "comp-guid", name: str = "Comp") -> MagicMock:
        comp = MagicMock()
        comp.Insert.return_value = inserted
        comp.GetChildren.return_value = children
        comp.Name = name
        comp.Identifier.GUID = guid
        return comp

    @staticmethod
    def _host(existing: list | None = None) -> MagicMock:
        host = MagicMock()
        host.Identifier.GUID = "host-guid"
        host.GetComponents.return_value = existing or []
        return host

    @staticmethod
    def _children(size: int) -> MagicMock:
        children = MagicMock()
        children.GetSize.return_value = size
        return children

    def test_component_with_children_is_not_reported(self):
        report = tekla_utils.InsertReport()
        assert tekla_utils._try_insert(self._comp(True, self._children(3)), self._host(), report) is True
        assert report == tekla_utils.InsertReport()

    @pytest.mark.parametrize("children_size", [0, None])
    def test_component_without_children_is_kept_and_reported(self, children_size):
        children = None if children_size is None else self._children(children_size)
        comp = self._comp(True, children)
        report = tekla_utils.InsertReport()
        assert tekla_utils._try_insert(comp, self._host(), report) is True
        assert report.empty == [{"name": "Comp", "guid": "comp-guid", "host_guid": "host-guid"}]
        assert report.refused == []
        comp.Delete.assert_not_called()

    def test_refused_insert_on_a_host_with_the_same_component_is_already_exists(self):
        earlier = self._comp(True, self._children(2), guid="earlier-guid", name="comp")
        report = tekla_utils.InsertReport()
        assert tekla_utils._try_insert(self._comp(False, None), self._host([earlier]), report) is False
        assert report.refused == [{"name": "Comp", "host_guid": "host-guid", "reason": "already_exists"}]

    def test_refused_insert_ignores_its_own_leftover_component(self):
        comp = self._comp(False, None)
        report = tekla_utils.InsertReport()
        assert tekla_utils._try_insert(comp, self._host([comp]), report) is False
        assert report.refused[0]["reason"] == "insert_failed"

    def test_refused_insert_on_a_host_without_the_component_is_refused(self):
        other = self._comp(True, self._children(1), guid="other-guid", name="Another")
        report = tekla_utils.InsertReport()
        assert tekla_utils._try_insert(self._comp(False, None), self._host([other]), report) is False
        assert report.refused[0]["reason"] == "insert_failed"

    def test_without_a_report_nothing_is_collected(self):
        assert tekla_utils._try_insert(self._comp(False, None), self._host()) is False
        assert tekla_utils._try_insert(self._comp(True, None), self._host()) is True


class TestInsertHelpersPassTheReport:
    """`insert_component` and `insert_detail` hand the host and the report to `_try_insert`."""

    def test_insert_component(self):
        host, report = MagicMock(), tekla_utils.InsertReport()
        with patch.object(tekla_utils, "Component"), patch.object(tekla_utils, "ComponentInput"), patch.object(tekla_utils, "_try_insert", return_value=True) as try_insert:
            assert tekla_utils.insert_component(host, MagicMock(properties=None), report) is True
        assert try_insert.call_args.args[1:] == (host, report)

    def test_insert_detail(self):
        host, report = MagicMock(), tekla_utils.InsertReport()
        with patch.object(tekla_utils, "Detail"), patch.object(tekla_utils, "Vector"), patch.object(tekla_utils, "_try_insert", return_value=True) as try_insert:
            assert tekla_utils.insert_detail(host, MagicMock(properties=None), MagicMock(), report=report) is True
        assert try_insert.call_args.args[1:] == (host, report)
