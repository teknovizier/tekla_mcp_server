"""
Unit tests for `create_section_view` and its Tekla-side helpers.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available, since `drawings_provider` transitively imports `tekla/loader.py`.
The Tekla model and drawing are mocked, only the .NET geometry types are real.
"""

import os
from contextlib import ExitStack, nullcontext
from unittest.mock import MagicMock, patch

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.geometry import BBox, OrientedBox
from tekla_mcp_server.providers.drawings_provider import _main_part_guid, _section_cut, create_section_view
from tekla_mcp_server.tekla.loader import CoordinateSystem, Point
from tekla_mcp_server.tekla.utils import get_solid_vertices
from tekla_mcp_server.tekla.wrappers.model_object import TeklaBeam, TeklaContourPlate
from tekla_mcp_server.tekla.wrappers.view import TeklaDrawingView

MODULE = "tekla_mcp_server.providers.drawings_provider"
PART = "MCP_TEST_PART"
# Wall of the live test drawing in its front view, which here equals global X/Y
WALL_MIN, WALL_MAX = (-5460.0, -1590.0, -100.0), (120.0, 1590.0, 100.0)
SHEET = (420.0, 1188.0)


class _Enum:
    """Minimal .NET-style enumerator over a fixed list."""

    def __init__(self, items):
        self._items = list(items)
        self._i = -1

    def MoveNext(self) -> bool:
        self._i += 1
        return self._i < len(self._items)

    @property
    def Current(self):
        return self._items[self._i]


def _mark(left: tuple[float, float], right: tuple[float, float]) -> MagicMock:
    """Return a section mark stub with the given points."""
    return MagicMock(LeftPoint=MagicMock(X=left[0], Y=left[1]), RightPoint=MagicMock(X=right[0], Y=right[1]))


class TestSectionCut:
    def test_vertical(self):
        assert _section_cut(_mark((120.0, 1740.0), (120.0, -1740.0))) == "vertical"

    def test_horizontal(self):
        assert _section_cut(_mark((-5600.0, -1090.0), (270.0, -1090.0))) == "horizontal"


class TestMainPartGuid:
    @staticmethod
    def _assembly(assembly_id: int, main_guid: str | None, parent: MagicMock | None = None) -> MagicMock:
        main = MagicMock() if main_guid else None
        if main:
            main.Identifier.GUID.ToString.return_value = main_guid
        assembly = MagicMock()
        assembly.Identifier.ID = assembly_id
        assembly.GetAssembly.return_value = parent
        assembly.GetMainPart.return_value = main
        return assembly

    def test_climbs_to_the_top_assembly(self):
        # A lifting loop is the main part of its own steel sub-assembly inside the cast unit
        cast_unit = self._assembly(1, "WALL")
        loop_assembly = self._assembly(2, "LOOP", parent=cast_unit)
        part = MagicMock()
        part.GetAssembly.return_value = loop_assembly
        assert _main_part_guid(part, {}) == "WALL"

    def test_reads_each_assembly_once(self):
        assembly = self._assembly(1, "WALL")
        part = MagicMock()
        part.GetAssembly.return_value = assembly
        cache: dict[int, str | None] = {}
        _main_part_guid(part, cache)
        _main_part_guid(part, cache)
        assembly.GetMainPart.assert_called_once()

    def test_no_assembly(self):
        part = MagicMock()
        part.GetAssembly.return_value = None
        assert _main_part_guid(part, {}) is None


class TestGetSolidVertices:
    def test_collects_every_loop_vertex(self):
        loops = [MagicMock(), MagicMock()]
        loops[0].GetVertexEnumerator.return_value = _Enum([Point(0, 0, 0), Point(1, 0, 0)])
        loops[1].GetVertexEnumerator.return_value = _Enum([Point(0, 2, 0)])
        face = MagicMock()
        face.GetLoopEnumerator.return_value = _Enum(loops)
        part = MagicMock()
        part.get_solid.return_value.GetFaceEnumerator.return_value = _Enum([face])
        assert [(p.X, p.Y) for p in get_solid_vertices(part)] == [(0, 0), (1, 0), (0, 2)]

    def test_no_solid(self):
        part = MagicMock()
        part.get_solid.return_value = None
        assert get_solid_vertices(part) == []


class TestViewRestriction:
    @staticmethod
    def _view(lo: tuple[float, float, float], hi: tuple[float, float, float]) -> TeklaDrawingView:
        view = MagicMock()
        view.ViewCoordinateSystem = CoordinateSystem()
        view.RestrictionBox.MinPoint = Point(*lo)
        view.RestrictionBox.MaxPoint = Point(*hi)
        return TeklaDrawingView(view)

    def test_restriction_box(self):
        assert self._view((-10, -20, -5), (30, 40, 5)).restriction_box == BBox(-10, -20, 30, 40)

    @pytest.mark.parametrize(
        ("points", "expected"),
        [
            ([Point(0, 0, 0), Point(5, 5, 1)], True),
            ([Point(100, 0, 0), Point(200, 5, 1)], False),
            # Right extent, but behind the view depth
            ([Point(0, 0, 50), Point(5, 5, 60)], False),
        ],
    )
    def test_shows(self, points, expected):
        assert self._view((-10, -20, -5), (30, 40, 5)).shows(points) is expected


def _require_settings(name: str, extension: str, label: str) -> None:
    """Stand in for `require_attribute_file` with one saved settings file besides 'standard'."""
    if name not in ("standard", "MCP_TEST_SECTION"):
        raise ValueError(f"{label} '{name}' not found")


class _Setup:
    """Mocks of the Tekla drawing and model around one call of `create_section_view`."""

    def __init__(self, part_kind: type = TeklaBeam, restriction: BBox = BBox(-6000.0, -2000.0, 1000.0, 2000.0), frame: BBox = BBox(10.0, 900.0, 40.0, 1050.0)):
        self.part = MagicMock()
        self.part.StartPoint = Point(120.0, -1590.0, 0.0)
        self.part.EndPoint = Point(-5490.0, -1590.0, 0.0)
        self.wrapped = MagicMock(spec=part_kind)

        self.mark = MagicMock()
        self.section = MagicMock(view_key="SectionView_1", frame_box=frame)
        self.section.name = "31"
        self.section.view.Origin.X = 0.0
        self.section.view.Origin.Y = 0.0
        self.section.modify.return_value = True

        self.parent = MagicMock(view_key="FrontView_1", is_sheet=False, view_type="FrontView", scale=20.0, restriction_box=restriction, frame_box=BBox(-430.0, 950.0, -66.0, 1200.0))
        self.parent.view.ViewCoordinateSystem = CoordinateSystem()
        self.parent.shows.return_value = True
        self.parent.to_view_coords.side_effect = lambda p: (p.X, p.Y)
        self.parent.create_section.return_value = (self.section, self.mark)

        self.drawing = MagicMock(sheet_size=SHEET)
        self.drawing.commit_changes.return_value = True
        self.handler = MagicMock()
        self.handler.require_active_drawing.return_value = self.drawing
        self.handler.get_view_by_key.return_value = self.parent
        self.handler.get_drawing_views.return_value = [self.parent]
        self.model = MagicMock()
        self.model.get_object_by_guid.return_value = self.part

    def run(self, **kwargs):
        """Call the tool with these mocks and return its structured content."""
        box = OrientedBox.from_local_extent((0, 0, 0), (1, 0, 0), (0, 1, 0), WALL_MIN, WALL_MAX)
        with ExitStack() as stack:
            for name, value in {
                "TeklaDrawingHandler": MagicMock(return_value=self.handler),
                "TeklaModel": MagicMock(return_value=self.model),
                "require_attribute_file": MagicMock(side_effect=_require_settings),
                "wrap_model_object": MagicMock(return_value=self.wrapped),
                "WorkPlaneScope": MagicMock(return_value=nullcontext(MagicMock())),
                "get_oriented_box": MagicMock(return_value=box),
                "detect_section_parents": MagicMock(return_value={}),
                "compute_section_alignment": MagicMock(return_value=None),
                "_describe_model_object": MagicMock(return_value={"guid": PART}),
            }.items():
                stack.enter_context(patch(f"{MODULE}.{name}", value))
            return create_section_view(**({"view_key": "FrontView_1", "part_guid": PART, "cut": "vertical"} | kwargs)).structured_content


class TestCreateSectionView:
    def test_cuts_at_the_real_start_edge(self):
        setup = _Setup()
        result = setup.run()
        assert result["status"] == "success"
        (left, right, depth_up, depth_down, *_), _ = setup.parent.create_section.call_args
        # Looking right puts the left point on top. The line sticks out 7.5 sheet mm at 1:20
        assert (left, right) == ((120.0, 1740.0), (120.0, -1740.0))
        assert (depth_up, depth_down) == (500.0, 500.0)
        assert result["mark_points_in_view"] == {"left": [120.0, 1740.0], "right": [120.0, -1740.0]}
        assert (result["cut"], result["direction"], result["anchor"]) == ("vertical", "right", "start")

    def test_end_edge_and_offset(self):
        setup = _Setup()
        setup.run(anchor="end", offset=300.0)
        (left, _, *_), _ = setup.parent.create_section.call_args
        assert left[0] == pytest.approx(-5160.0)

    def test_end_points_are_read_again_in_the_global_plane(self):
        setup = _Setup()
        # As read in a local work plane, `Select()` inside the scope gives the global points
        setup.part.StartPoint, setup.part.EndPoint = setup.part.EndPoint, setup.part.StartPoint

        def select():
            setup.part.StartPoint, setup.part.EndPoint = setup.part.EndPoint, setup.part.StartPoint
            return True

        setup.part.Select.side_effect = select
        setup.run()
        (left, _, *_), _ = setup.parent.create_section.call_args
        assert left[0] == pytest.approx(120.0)

    def test_contour_plate_counts_from_the_low_edge_with_a_warning(self):
        setup = _Setup(part_kind=TeklaContourPlate)
        result = setup.run()
        (left, _, *_), _ = setup.parent.create_section.call_args
        assert left[0] == pytest.approx(-5460.0)
        assert result["status"] == "warning"

    def test_cropped_view_keeps_the_line_inside(self):
        setup = _Setup(restriction=BBox(-3000.0, -1000.0, 1000.0, 1000.0))
        setup.run()
        (left, right, *_), _ = setup.parent.create_section.call_args
        assert (left[1], right[1]) == (1150.0, -1150.0)

    def test_edge_outside_a_cropped_view_is_refused(self):
        setup = _Setup(restriction=BBox(-3000.0, -2000.0, 1000.0, 2000.0))
        result = setup.run(anchor="end")
        assert result["status"] == "error"
        assert "outside view" in result["message"]
        setup.parent.create_section.assert_not_called()

    def test_part_outside_the_view_is_refused(self):
        setup = _Setup()
        setup.parent.shows.return_value = False
        result = setup.run()
        assert result["status"] == "error"
        setup.parent.create_section.assert_not_called()

    @pytest.mark.parametrize(("is_sheet", "view_type"), [(True, "ContainerView"), (False, "_3DView")])
    def test_sheet_and_3d_views_are_refused(self, is_sheet, view_type):
        setup = _Setup()
        setup.parent.is_sheet, setup.parent.view_type = is_sheet, view_type
        assert setup.run()["status"] == "error"
        setup.parent.create_section.assert_not_called()

    def test_unknown_settings_are_refused(self):
        setup = _Setup()
        result = setup.run(mark_settings="NO_SUCH_MARK")
        assert result["status"] == "error"
        assert "NO_SUCH_MARK" in result["message"]

    def test_non_part_is_refused(self):
        setup = _Setup()
        setup.wrapped = MagicMock(spec=object)
        assert setup.run()["status"] == "error"

    def test_failed_placement_removes_the_section(self):
        setup = _Setup()
        setup.section.modify.side_effect = RuntimeError("Modify failed")
        result = setup.run()
        assert result["status"] == "error"
        setup.section.delete.assert_called_once()
        setup.mark.Delete.assert_called_once()

    def test_failed_commit_removes_the_section(self):
        setup = _Setup()
        setup.drawing.commit_changes.side_effect = [False, True]
        assert setup.run()["status"] == "error"
        setup.section.delete.assert_called_once()

    def test_view_off_the_sheet_warns(self):
        setup = _Setup(frame=BBox(433.0, 1010.0, 459.0, 1150.0))
        result = setup.run()
        assert result["status"] == "warning"
        assert any("sheet" in w for w in result["warnings"])
