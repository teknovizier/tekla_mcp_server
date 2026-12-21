"""
Unit tests for pure drawing helpers in `tekla.drawing_utils`.

These tests require a live Tekla Structures environment and will be skipped in CI environments
where Tekla is not available, since `drawing_utils` transitively imports `tekla/loader.py`.
"""

import logging
import os
from types import SimpleNamespace

import pytest

if os.getenv("CI") == "true":
    pytest.skip("Skipping all tests (Tekla not available in CI)", allow_module_level=True)

from tekla_mcp_server.tekla.drawing_utils import (
    _curved_dimension_lengths,
    _angle_dimension_value,
    _extract_mark_target,
    _radius_dimension_value,
    _straight_dimension_length,
    assign_sheet_number,
    color_for_issue_types,
    compute_section_alignment,
    detect_section_parents,
    find_section_mark_owners,
    render_content_elements,
    detect_sheet_grid,
)
from tekla_mcp_server.tekla.loader import DotPrintPaperSize, DrawingColors


class StubEnumerator:
    """Mimics a .NET DrawingObjectEnumerator (MoveNext/Current)."""

    def __init__(self, items):
        self._items = list(items)
        self._index = -1

    def MoveNext(self):
        self._index += 1
        if self._index < len(self._items):
            self.Current = self._items[self._index]
            return True
        return False


def _related(obj_id):
    """A related drawing object carrying a ModelIdentifier.ID (or none)."""
    if obj_id is None:
        return SimpleNamespace()  # e.g. a LeaderLine: no ModelIdentifier
    return SimpleNamespace(ModelIdentifier=SimpleNamespace(ID=obj_id))


class StubRelatedMark:
    def __init__(self, related):
        self._related = related

    def GetRelatedObjects(self):
        return StubEnumerator(self._related)


class StubModel:
    """Resolves an integer ID to a model object whose GUID is f"guid-{id}"."""

    def __init__(self, missing=()):
        self._missing = set(missing)

    def get_object_by_id(self, object_id):
        if object_id in self._missing:
            return None
        guid = SimpleNamespace(ToString=lambda: f"guid-{object_id}")
        return SimpleNamespace(Identifier=SimpleNamespace(GUID=guid))


class TestExtractMarkTarget:
    def test_part_target_resolves_to_guid(self):
        # LeaderLine (no identifier) is skipped, the Part's ID resolves to a GUID.
        mark = StubRelatedMark([_related(None), _related(84981920)])
        assert _extract_mark_target(mark, StubModel()) == "guid-84981920"

    def test_first_resolvable_target_wins(self):
        mark = StubRelatedMark([_related(10), _related(20)])
        assert _extract_mark_target(mark, StubModel()) == "guid-10"

    def test_weldmark_with_only_leaderline_returns_none(self):
        mark = StubRelatedMark([_related(None)])
        assert _extract_mark_target(mark, StubModel()) is None

    def test_zero_id_is_skipped(self):
        mark = StubRelatedMark([_related(0), _related(7)])
        assert _extract_mark_target(mark, StubModel()) == "guid-7"

    def test_unresolvable_id_is_skipped(self):
        # An ID the model cannot resolve is passed over for the next candidate.
        mark = StubRelatedMark([_related(5), _related(8)])
        assert _extract_mark_target(mark, StubModel(missing={5})) == "guid-8"

    def test_none_enumerator_returns_none(self):
        assert _extract_mark_target(SimpleNamespace(GetRelatedObjects=lambda: None), StubModel()) is None

    def test_call_failure_returns_none(self):
        def boom():
            raise RuntimeError("no related objects")

        assert _extract_mark_target(SimpleNamespace(GetRelatedObjects=boom), StubModel()) is None


class StubMark:
    def __init__(self, lp, rp):
        self.LeftPoint = SimpleNamespace(X=lp[0], Y=lp[1])
        self.RightPoint = SimpleNamespace(X=rp[0], Y=rp[1])


class StubView:
    """View whose coordinate system is the model's, moved by `cs_offset` (model mm)."""

    def __init__(self, view_key, name, view_type, origin=(0.0, 0.0), scale=30.0, section_marks=(), cs_offset=(0.0, 0.0)):
        self.view_key = view_key
        self.name = name
        self.view_type = view_type
        self.origin_x, self.origin_y = origin
        self.scale = scale
        self.cs_offset = cs_offset
        self._section_marks = list(section_marks)

    def get_section_marks(self):
        return self._section_marks

    def from_view_coords(self, x, y):
        return (x + self.cs_offset[0], y + self.cs_offset[1])

    def to_view_coords(self, point):
        return (point[0] - self.cs_offset[0], point[1] - self.cs_offset[1])

    def to_sheet(self, x, y):
        return (self.origin_x + x / self.scale, self.origin_y + y / self.scale)


class TestDetectSectionParents:
    def test_matches_section_view_to_mark_owner(self):
        mark = StubMark((872.0, 167.1), (4463.7, 167.1))
        parent = StubView("FrontView_1", "MAIN", "FrontView", section_marks=[("B", mark)])
        child = StubView("SectionView_2", "B", "SectionView")
        assert detect_section_parents([parent, child]) == {"SectionView_2": ("FrontView_1", mark)}

    def test_section_without_matching_mark_is_omitted(self):
        parent = StubView("FrontView_1", "MAIN", "FrontView", section_marks=[("A", StubMark((0, 0), (100, 0)))])
        child = StubView("SectionView_2", "B", "SectionView")
        assert detect_section_parents([parent, child]) == {}

    def test_non_section_views_are_omitted(self):
        parent = StubView("FrontView_1", "MAIN", "FrontView", section_marks=[("B", StubMark((0, 0), (100, 0)))])
        detail = StubView("DetailView_2", "B", "DetailView")
        assert detect_section_parents([parent, detail]) == {}

    def test_a_view_is_not_its_own_parent(self):
        # A section view that also carries a mark of its own name must not
        # match itself.
        view = StubView("SectionView_1", "B", "SectionView", section_marks=[("B", StubMark((0, 0), (100, 0)))])
        assert detect_section_parents([view]) == {}

    def test_duplicate_mark_name_warns_and_picks_first(self, caplog):
        # Two views holding a mark of the same name is ambiguous: the first by
        # insertion order wins, and a warning is logged so it is not silent.
        m1 = StubMark((0, 0), (100, 0))
        m2 = StubMark((0, 50), (100, 50))
        parent1 = StubView("FrontView_1", "MAIN", "FrontView", section_marks=[("B", m1)])
        parent2 = StubView("FrontView_3", "OTHER", "FrontView", section_marks=[("B", m2)])
        child = StubView("SectionView_2", "B", "SectionView")
        with caplog.at_level(logging.WARNING):
            result = detect_section_parents([parent1, parent2, child])
        assert result == {"SectionView_2": ("FrontView_1", m1)}
        assert any("matches section marks" in r.message for r in caplog.records)


class TestFindSectionMarkOwners:
    def test_lists_every_candidate(self):
        m1 = StubMark((0, 0), (100, 0))
        m2 = StubMark((0, 50), (100, 50))
        parent1 = StubView("FrontView_1", "MAIN", "FrontView", section_marks=[("B", m1)])
        parent2 = StubView("FrontView_3", "OTHER", "FrontView", section_marks=[("B", m2)])
        child = StubView("SectionView_2", "B", "SectionView")
        assert find_section_mark_owners([parent1, parent2, child]) == {"SectionView_2": [("FrontView_1", m1), ("FrontView_3", m2)]}

    def test_section_without_mark_is_omitted(self):
        child = StubView("SectionView_2", "B", "SectionView")
        assert find_section_mark_owners([child]) == {}


class TestComputeSectionAlignment:
    # Geometry captured from a real drawing. Every view in that
    # drawing shares scale 20.0, so the mark-projection term cancels and
    # `delta` reduces to a plain origin difference on the cut axis. The
    # expected values below are therefore hand-verifiable from the origins
    # (not produced by the formula under test), e.g. section 3 on the X axis:
    # 180.9 - 203.7 = -22.8.
    @pytest.mark.parametrize(
        "child_name, mark, parent_origin, child_origin, expected_axis, expected_delta",
        [
            # section 7: horizontal cut, already aligned (164.0 - 164.0)
            ("7", StubMark((814.7, -200.8), (-2488.7, -200.8)), (164.0, 777.6), (164.0, 659.7), "x", 0.0),
            # section 3: horizontal cut, misaligned (180.9 - 203.7)
            ("3", StubMark((197.7, 1607.4), (-2144.4, 1607.4)), (180.9, 1073.8), (203.7, 960.4), "x", -22.8),
            # section 1: vertical cut, misaligned (1073.8 - 1055.4)
            ("1", StubMark((-1232.3, 1641.6), (-1232.3, -1663.4)), (180.9, 1073.8), (258.3, 1055.4), "y", 18.4),
            # section 6: vertical cut, misaligned (777.6 - 753.0)
            ("6", StubMark((-1462.0, 1703.1), (-1462.0, -1637.2)), (164.0, 777.6), (235.1, 753.0), "y", 24.6),
        ],
    )
    def test_real_drawing_geometry(self, child_name, mark, parent_origin, child_origin, expected_axis, expected_delta):
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=parent_origin, scale=20.0)
        child = StubView("SectionView_C", child_name, "SectionView", origin=child_origin, scale=20.0)
        axis, delta = compute_section_alignment(child, parent, mark)
        assert axis == expected_axis
        assert delta == pytest.approx(expected_delta, abs=0.05)

    def test_child_origin_offset_recovers_exactly(self):
        # Section 7 is aligned at origin_x=164.0 (delta 0). Moving the child a
        # known +250 mm on the cut axis must yield delta=-250 to undo it. The
        # ground truth is the chosen offset, not the formula's own output.
        mark = StubMark((814.7, -200.8), (-2488.7, -200.8))
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(164.0, 777.6), scale=20.0)
        child = StubView("SectionView_C", "7", "SectionView", origin=(164.0 + 250.0, 659.7), scale=20.0)
        axis, delta = compute_section_alignment(child, parent, mark)
        assert axis == "x"
        assert delta == pytest.approx(-250.0, abs=0.05)

    def test_parent_origin_shift_moves_delta(self):
        # Section 1 needs delta 18.4 against parent origin_y=1073.8. Shifting
        # the parent +100 mm on the cut axis must add exactly +100 to delta.
        mark = StubMark((-1232.3, 1641.6), (-1232.3, -1663.4))
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(180.9, 1073.8 + 100.0), scale=20.0)
        child = StubView("SectionView_C", "1", "SectionView", origin=(258.3, 1055.4), scale=20.0)
        axis, delta = compute_section_alignment(child, parent, mark)
        assert axis == "y"
        assert delta == pytest.approx(118.4, abs=0.05)

    def test_scale_projects_mark_midpoint(self):
        # Equal scales hide the projection term, so this synthetic case uses
        # DIFFERENT parent/child scales. Moving the cut midpoint by +600 mm
        # must shift the X delta by 600 * (1/parent.scale - 1/child.scale)
        # = 600 * (1/30 - 1/20) = -10.0. This pins the `mid / scale` division
        # independently of any absolute value.
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(0.0, 0.0), scale=30.0)
        child = StubView("SectionView_C", "X", "SectionView", origin=(0.0, 0.0), scale=20.0)
        near = StubMark((300.0, 0.0), (-300.0, 0.0))  # midpoint X = 0
        far = StubMark((900.0, 0.0), (300.0, 0.0))  # midpoint X = 600
        _, delta_near = compute_section_alignment(child, parent, near)
        axis, delta_far = compute_section_alignment(child, parent, far)
        assert axis == "x"
        assert delta_far - delta_near == pytest.approx(-10.0, abs=0.05)

    def test_child_coordinate_system_offset_is_followed(self):
        # The section's own coordinate system starts 600 model mm further along X than the
        # parent's. The cut midpoint then sits at local X -600 in the section, so at 1:20 the
        # section must move +30 mm, a case the old origin-only formula got wrong.
        mark = StubMark((300.0, 0.0), (-300.0, 0.0))
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(0.0, 0.0), scale=20.0)
        child = StubView("SectionView_C", "X", "SectionView", origin=(0.0, 0.0), scale=20.0, cs_offset=(600.0, 0.0))
        axis, delta = compute_section_alignment(child, parent, mark)
        assert axis == "x"
        assert delta == pytest.approx(30.0)

    def test_live_mixed_scale_section(self):
        # Section 34 on the live drawing: 1:30 under a 1:20 parent, aligned when its origin is -153.545
        mark = StubMark((270.0, 1290.0), (-5610.0, 1290.0))
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(-109.045, 1080.55), scale=20.0)
        child = StubView("SectionView_C", "34", "SectionView", origin=(-153.545 + 12.0, 561.3), scale=30.0)
        axis, delta = compute_section_alignment(child, parent, mark)
        assert axis == "x"
        assert delta == pytest.approx(-12.0, abs=1e-6)

    def test_mark_without_endpoints_returns_none(self):
        # A mark missing LeftPoint/RightPoint cannot be projected.
        bad_mark = SimpleNamespace()
        parent = StubView("FrontView_P", "PARENT", "FrontView", origin=(0.0, 0.0), scale=20.0)
        child = StubView("SectionView_C", "1", "SectionView", origin=(0.0, 0.0), scale=20.0)
        assert compute_section_alignment(child, parent, bad_mark) is None


class TestDetectSheetGrid:
    def test_single_sheet_returns_none(self):
        assert detect_sheet_grid(420, 297) is None

    def test_4x_a3_landscape_stacked_vertically(self):
        # Real-world example: a sheet combining 4 A3-landscape pages stacked
        # vertically (420mm wide, 4 * 297mm tall).
        assert detect_sheet_grid(420.0, 1188.0) == (DotPrintPaperSize.A3, 1, 4)

    def test_no_clean_tiling_returns_none(self):
        assert detect_sheet_grid(420, 1000) is None


class TestAssignSheetNumber:
    # Real-world example: a 420 x 1188mm sheet tiled as 1 col x 4 rows of
    # A3-landscape (420 x 297mm) pages, numbered top-to-bottom.
    TILE_WIDTH = 420.0
    TILE_HEIGHT = 297.0
    COLS = 1
    ROWS = 4

    def test_view_in_top_row_is_sheet_1(self):
        # SectionView_1738: frame_origin=(73.8, 955.3), small frame fully inside row 0
        assert assign_sheet_number(73.8, 955.3, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 1

    def test_view_in_second_row_is_sheet_2(self):
        # FrontView_1899: frame_origin=(46.4, 673.3), small frame fully inside row 1
        assert assign_sheet_number(46.4, 673.3, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 2

    def test_view_in_bottom_row_is_sheet_4(self):
        # SectionView_1732: frame_origin=(61.5, 190.3), small frame fully inside row 3
        assert assign_sheet_number(61.5, 190.3, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 4

    def test_view_on_row_boundary_is_sheet_3(self):
        # frame_origin_y exactly on the boundary between rows 1 and 2 (from
        # the bottom): the frame overlaps only row_from_bottom=1 -> sheet 3.
        assert assign_sheet_number(0.0, 297.0, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 3

    def test_view_outside_grid_returns_none(self):
        # SectionView_1646: frame_origin=(3483.1, 1546.6), entirely outside
        # the 420 x 1188mm sheet grid.
        assert assign_sheet_number(3483.1, 1546.6, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) is None

    def test_view_mostly_on_lower_sheet_assigned_there(self):
        # frame_origin_y=250 falls within row_from_bottom=0 (sheet 4), but
        # the 100mm-tall frame extends to y=350, putting most of its area
        # (53mm vs 47mm) in row_from_bottom=1 (sheet 3), which wins by overlap area
        assert assign_sheet_number(0.0, 250.0, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 3

    def test_view_extending_past_right_edge_assigned_largest_overlap(self):
        # frame_origin_x=350 with width=100 extends to x=450, past the
        # grid's right edge at x=420 (TILE_WIDTH * COLS).
        assert assign_sheet_number(350.0, 0.0, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 4

    def test_view_extending_past_top_edge_assigned_largest_overlap(self):
        # frame_origin_y=1150 with height=100 extends to y=1250, past the
        # grid's top edge at y=1188 (TILE_HEIGHT * ROWS).
        assert assign_sheet_number(0.0, 1150.0, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 1

    def test_view_spanning_and_overflowing_assigned_largest_overlap(self):
        # frame_origin=(350, 250), 100x100mm frame: x range 350-450 overflows
        # past the grid's right edge (420), and y range 250-350 spans the
        # row_from_bottom=0/1 boundary (as in test_view_mostly_on_lower_sheet_assigned_there).
        assert assign_sheet_number(350.0, 250.0, 100.0, 100.0, self.TILE_WIDTH, self.TILE_HEIGHT, self.COLS, self.ROWS) == 3


class TestColorForIssueTypes:
    """Tests for `color_for_issue_types` - the cloud color lookup for a merged collision issue."""

    def test_single_type_returns_mapped_color(self):
        assert color_for_issue_types({"cross_sheet_collision"}) == DrawingColors.Red

    def test_each_geometry_collision_type_maps_to_red(self):
        for type_ in ("cross_sheet_collision", "cross_view_same_sheet_collision", "collides_with_sheet"):
            assert color_for_issue_types({type_}) == DrawingColors.Red

    def test_each_marks_overlap_type_maps_to_blue(self):
        for type_ in ("marks_text_overlap", "marks_leader_overlap", "marks_text_leader_overlap"):
            assert color_for_issue_types({type_}) == DrawingColors.Blue

    def test_each_outside_sheet_type_maps_to_cyan(self):
        for type_ in ("out_of_grid_with_content", "content_out_of_sheet"):
            assert color_for_issue_types({type_}) == DrawingColors.Cyan

    def test_multiple_types_first_declared_match_wins(self):
        # collides_with_sheet (Red) is declared before content_out_of_sheet (Cyan)
        # in _ISSUE_COLOR_MAP, so a merged issue carrying both resolves to Red.
        assert color_for_issue_types({"content_out_of_sheet", "collides_with_sheet"}) == DrawingColors.Red

    def test_unknown_type_falls_back_to_magenta(self):
        assert color_for_issue_types({"some_future_check"}) == DrawingColors.Magenta

    def test_empty_types_falls_back_to_magenta(self):
        assert color_for_issue_types(set()) == DrawingColors.Magenta


class TestStraightDimensionLength:
    @staticmethod
    def _pt(x: float, y: float = 0.0, z: float = 0.0) -> SimpleNamespace:
        return SimpleNamespace(X=x, Y=y, Z=z)

    def test_length_ignores_offset_distance(self):
        dim = SimpleNamespace(StartPoint=self._pt(0), EndPoint=self._pt(1500), UpDirection=self._pt(0, 1), Distance=250.0)
        assert _straight_dimension_length(dim) == 1500.0

    def test_offset_component_between_points_is_removed(self):
        dim = SimpleNamespace(StartPoint=self._pt(0, 0), EndPoint=self._pt(300, 40), UpDirection=self._pt(0, 1))
        assert _straight_dimension_length(dim) == 300.0

    def test_missing_points_returns_none(self):
        dim = SimpleNamespace(StartPoint=None, EndPoint=self._pt(10), UpDirection=self._pt(0, 1))
        assert _straight_dimension_length(dim) is None


def _pt(x: float, y: float = 0.0, z: float = 0.0) -> SimpleNamespace:
    return SimpleNamespace(X=x, Y=y, Z=z)


class TestCurvedDimensionLengths:
    @staticmethod
    def _arc(a1: tuple, a2: tuple, a3: tuple) -> SimpleNamespace:
        return SimpleNamespace(ArcPoint1=_pt(*a1), ArcPoint2=_pt(*a2), ArcPoint3=_pt(*a3))

    def test_half_circle_ccw(self):
        # Unit-radius-100 semicircle from (100, 0) over the top to (-100, 0)
        dim = self._arc((100, 0), (0, 100), (-100, 0))
        assert _curved_dimension_lengths(dim, [(100, 0), (-100, 0)]) == [314.2]

    def test_large_arc_uses_side_through_second_point(self):
        # Three quarters of a circle, not the short chord side
        dim = self._arc((100, 0), (-100, 0), (0, 100))
        assert _curved_dimension_lengths(dim, [(100, 0), (0, 100)]) == [471.2]

    def test_clockwise_and_unordered_points(self):
        dim = self._arc((-100, 0), (0, 100), (100, 0))
        assert _curved_dimension_lengths(dim, [(100, 0), (0, 100), (-100, 0)]) == [157.1, 157.1]

    def test_collinear_arc_points(self):
        assert _curved_dimension_lengths(self._arc((0, 0), (1, 0), (2, 0)), [(0, 0), (2, 0)]) == []


class TestRadiusAndAngleDimensions:
    def test_radius_from_three_arc_points(self):
        dim = SimpleNamespace(ArcPoint1=_pt(100, 0), ArcPoint2=_pt(0, 100), ArcPoint3=_pt(-100, 0))
        assert _radius_dimension_value(dim) == 100.0

    def test_radius_collinear_returns_none(self):
        dim = SimpleNamespace(ArcPoint1=_pt(0, 0), ArcPoint2=_pt(1, 0), ArcPoint3=_pt(2, 0))
        assert _radius_dimension_value(dim) is None

    def test_angle_is_smaller_of_two_sides(self):
        dim = SimpleNamespace(Origin=_pt(0, 0), Point1=_pt(1, 0), Point2=_pt(0, 1))
        assert _angle_dimension_value(dim) == 90.0
        dim = SimpleNamespace(Origin=_pt(0, 0), Point1=_pt(1, 0), Point2=_pt(1, -0.0001))
        assert _angle_dimension_value(dim) < 1


class PropertyElement(SimpleNamespace):
    """Stand-in for Tekla's PropertyElement. Name matches the real type."""


class TextElement(SimpleNamespace):
    """Stand-in for Tekla's TextElement. Name matches the real type."""


class ContainerElement(list):
    """Stand-in for Tekla's ContainerElement, which is itself iterable. Name matches the real type."""


class TestRenderContentElements:
    def test_nested_container_renders_like_a_flat_list(self):
        # A reinforcement mark keeps its elements in a container of their own
        content = [ContainerElement([PropertyElement(Value="A"), TextElement(Value="-"), PropertyElement(Value="REBAR-1")])]
        assert render_content_elements(content) == "A-REBAR-1"
