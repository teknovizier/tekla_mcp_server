"""
Unit tests for the oriented box geometry in geometry.py.
"""

import math

import numpy as np
import pytest

from tekla_mcp_server.geometry import (
    SECTION_LOOK,
    BBox,
    OrientedBox,
    aabb,
    aabb_gap,
    angle_label,
    axis_overlap,
    beside_offset,
    box_gap,
    box_sample_points,
    edited_contour,
    find_box_overlaps,
    join_section_group,
    points_reach_box,
    orientation,
    polyline_sample_points,
    push_clear,
    resolve_section_direction,
    ranked_axes,
    relation,
    search_extents,
    section_cut_at,
    section_cut_points,
    segment_distances,
    shifted_ends,
    smaller_box,
    sticks_out,
    sides,
)

X = (1.0, 0.0, 0.0)
Y = (0.0, 1.0, 0.0)


def _box(lo: tuple[float, float, float], hi: tuple[float, float, float], axis_x=X, axis_y=Y, origin=(0.0, 0.0, 0.0)) -> OrientedBox:
    """Build a box from a local extent, axis-aligned by default."""
    return OrientedBox.from_local_extent(origin, axis_x, axis_y, lo, hi)


def _plan_axes(degrees: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Local X and Y axes rotated in plan by the given angle."""
    a = math.radians(degrees)
    return (math.cos(a), math.sin(a), 0.0), (-math.sin(a), math.cos(a), 0.0)


def _extent(lo: tuple[float, float, float], hi: tuple[float, float, float]) -> tuple[np.ndarray, np.ndarray]:
    """Axis-aligned extent as numpy corners."""
    return np.array(lo, dtype=float), np.array(hi, dtype=float)


class TestOrientedBox:
    def test_from_local_extent_center_and_half(self):
        box = _box((0, -100, 0), (6000, 100, 3000))
        assert box.center == pytest.approx((3000, 0, 1500))
        assert box.half == pytest.approx((3000, 100, 1500))

    def test_from_local_extent_orthogonalizes_y(self):
        box = _box((0, 0, 0), (1, 1, 1), axis_x=(2.0, 0.0, 0.0), axis_y=(1.0, 3.0, 0.0))
        assert box.axes[0] == pytest.approx(X)
        assert box.axes[1] == pytest.approx(Y)
        assert box.axes[2] == pytest.approx((0, 0, 1))

    def test_from_local_extent_with_offset_origin_and_rotation(self):
        x, y = _plan_axes(90)
        box = _box((0, 0, 0), (10, 2, 4), axis_x=x, axis_y=y, origin=(100, 0, 0))
        assert box.center == pytest.approx((99, 5, 2))

    def test_equal_boxes_compare_by_identity(self):
        a = _box((0, 0, 0), (1, 1, 1))
        b = _box((0, 0, 0), (1, 1, 1))
        assert a == a and a != b
        assert len({a, b, a}) == 2

    def test_corners_are_distinct(self):
        corners = _box((0, 0, 0), (1, 2, 3)).corners()
        assert corners.shape == (8, 3)
        assert len(np.unique(corners, axis=0)) == 8

    def test_aabb_of_rotated_box(self):
        x, y = _plan_axes(45)
        lo, hi = aabb([_box((0, -1, 0), (10, 1, 1), axis_x=x, axis_y=y)])
        assert hi[0] - lo[0] == pytest.approx(10 / math.sqrt(2) + 2 / math.sqrt(2))


class TestBoxSamplePoints:
    def test_points_run_along_the_long_axis(self):
        points = box_sample_points(_box((0, 0, 0), (100, 10, 1000)))
        assert points.shape == (5, 3)
        assert points[:, 0] == pytest.approx([50] * 5)
        assert points[:, 1] == pytest.approx([5] * 5)
        assert points[:, 2] == pytest.approx([100, 300, 500, 700, 900])

    def test_rotated_box_points_stay_inside_it(self):
        x, y = _plan_axes(30)
        box = _box((0, -10, -10), (2000, 10, 10), axis_x=x, axis_y=y, origin=(500, 500, 0))
        points = box_sample_points(box)
        assert box.distance_to_points(points) == pytest.approx([0] * 5)
        assert np.linalg.norm(points[-1] - points[0]) == pytest.approx(1600)


class TestPolylineSamplePoints:
    def test_five_points_per_leg_without_the_ends(self):
        points = polyline_sample_points([(0, 0, 0), (100, 0, 0), (100, 0, 50)])
        assert points.shape == (10, 3)
        assert points[:5, 0] == pytest.approx([10, 30, 50, 70, 90])
        assert points[5:, 2] == pytest.approx([5, 15, 25, 35, 45])
        assert not any(np.allclose(p, (100, 0, 0)) for p in points)

    def test_single_point_is_kept(self):
        assert polyline_sample_points([(1, 2, 3)]) == pytest.approx(np.array([[1, 2, 3]]))

    def test_empty_polyline(self):
        assert polyline_sample_points([]).shape == (0, 3)


class TestSegmentDistances:
    @pytest.mark.parametrize(
        "p1, q1, p2, q2, expected",
        [
            ((0, 0, 0), (10, 0, 0), (0, 5, 0), (10, 5, 0), 5.0),  # parallel
            ((0, 0, 0), (10, 0, 0), (5, -5, 3), (5, 5, 3), 3.0),  # skew crossing
            ((0, 0, 0), (10, 0, 0), (13, 4, 0), (20, 4, 0), 5.0),  # end to end
            ((0, 0, 0), (0, 0, 0), (3, 4, 0), (3, 4, 0), 5.0),  # both points
            ((0, 0, 0), (0, 0, 0), (-5, 2, 0), (5, 2, 0), 2.0),  # point to segment
            ((-5, 2, 0), (5, 2, 0), (0, 0, 0), (0, 0, 0), 2.0),  # segment to point
            ((0, 0, 0), (10, 0, 0), (-4, 3, 0), (-4, 9, 0), 5.0),  # beyond the start
        ],
    )
    def test_cases(self, p1, q1, p2, q2, expected):
        assert float(segment_distances(*(np.array(p, dtype=float) for p in (p1, q1, p2, q2)))) == pytest.approx(expected)

    def test_all_pairs_at_once(self):
        starts = np.array([[0, 0, 0], [0, 10, 0]], dtype=float)
        ends = starts + (10, 0, 0)
        result = segment_distances(starts[:, None], ends[:, None], starts[None, :] + (0, 0, 3), ends[None, :] + (0, 0, 3))
        assert result.shape == (2, 2)
        assert result == pytest.approx(np.array([[3.0, math.hypot(10, 3)], [math.hypot(10, 3), 3.0]]))


class TestBoxGap:
    def test_beam_short_of_column(self):
        column = _box((-150, -150, 0), (150, 150, 3000))
        beam = _box((162, -100, 2500), (5000, 100, 2900))
        assert box_gap(column, beam) == pytest.approx((12.0, 0.0))

    def test_corner_to_corner_distance(self):
        a = _box((0, 0, 0), (1, 1, 1))
        b = _box((4, 5, 1), (6, 6, 2))
        assert box_gap(a, b)[0] == pytest.approx(5.0)

    def test_diagonal_beam_uses_its_own_box(self):
        x, y = _plan_axes(45)
        beam = _box((0, -50, -50), (10000 * math.sqrt(2), 50, 50), axis_x=x, axis_y=y)
        cube = _box((6900, 2900, -100), (7100, 3100, 100))
        # The beam's axis-aligned extent contains the cube, its box does not
        assert aabb_gap(aabb([beam]), aabb([cube])) == 0.0
        expected = (6900 - 3100) / math.sqrt(2) - 50
        assert box_gap(beam, cube)[0] == pytest.approx(expected, abs=0.01)

    def test_rotated_edge_to_edge(self):
        x, y = _plan_axes(45)
        a = _box((0, 0, 0), (10, 10, 10))
        # Rotated cube whose nearest edge faces the +X face of `a` at 5 mm
        half_diag = 5 * math.sqrt(2)
        b = _box((-5, -5, 0), (5, 5, 10), axis_x=x, axis_y=y, origin=(15 + half_diag, 5, 0))
        assert box_gap(a, b)[0] == pytest.approx(5.0)

    def test_skew_edges_closest(self):
        x, y = _plan_axes(45)
        a = _box((0, 0, 0), (10, 10, 10))
        # A rotated bar above `a`, crossing over its top edge region without touching
        b = _box((-50, -1, 0), (50, 1, 2), axis_x=x, axis_y=y, origin=(5, 5, 13))
        assert box_gap(a, b)[0] == pytest.approx(3.0)

    def test_penetration(self):
        a = _box((0, 0, 0), (100, 100, 100))
        b = _box((70, 0, 0), (200, 100, 100))
        assert box_gap(a, b) == pytest.approx((0.0, 30.0))

    def test_contained_box_penetration_includes_the_way_out(self):
        # A 20 mm box in the middle of a 100 mm box must move 60 mm to get clear
        a = _box((0, 0, 0), (100, 100, 100))
        b = _box((40, 40, 40), (60, 60, 60))
        assert box_gap(a, b) == pytest.approx((0.0, 60.0))

    def test_embed_near_a_face_penetrates_by_its_depth(self):
        wall = _box((0, 0, 0), (6000, 590, 3000))
        plate = _box((1000, 0, 1000), (1200, 10, 1200))
        assert box_gap(wall, plate) == pytest.approx((0.0, 10.0))

    def test_penetration_is_symmetric(self):
        a = _box((0, 0, 0), (100, 100, 100))
        b = _box((40, 40, 40), (60, 60, 60))
        assert box_gap(a, b) == pytest.approx(box_gap(b, a))

    def test_exact_contact_is_not_separated(self):
        wall = _box((0, -100, 0), (6000, 100, 3000))
        slab = _box((1000, -80, 3000), (2200, 5000, 3265))
        gap, depth = box_gap(wall, slab)
        assert gap == pytest.approx(0.0, abs=1e-9)
        assert depth == pytest.approx(0.0, abs=1e-9)


class TestRelation:
    @pytest.mark.parametrize(
        "gap, penetration, expected",
        [
            (0.0, 0.0, "touching"),  # modelled exactly in contact
            (0.5, 0.0, "touching"),
            (1.0, 0.0, "touching"),
            (0.0, 0.5, "touching"),
            (0.0, 30.0, "boxes_overlap"),
            (20.0, 0.0, "near"),
        ],
    )
    def test_relation(self, gap, penetration, expected):
        assert relation(gap, penetration, 1.0) == expected

    def test_boxes_from_spec(self):
        wall = _box((0, -100, 0), (6000, 100, 3000))
        assert relation(*box_gap(wall, _box((0, 100.5, 0), (10, 200, 10))), 1.0) == "touching"
        assert relation(*box_gap(wall, _box((0, 99.5, 0), (10, 200, 10))), 1.0) == "touching"
        assert relation(*box_gap(wall, _box((0, 70, 0), (10, 200, 10))), 1.0) == "boxes_overlap"
        assert relation(*box_gap(wall, _box((0, 120, 0), (10, 200, 10))), 1.0) == "near"


class TestAabb:
    def test_overlapping_extents(self):
        assert aabb_gap(_extent((0, 0, 0), (10, 10, 10)), _extent((5, 5, 5), (20, 20, 20))) == 0.0

    def test_separated_extents(self):
        assert aabb_gap(_extent((0, 0, 0), (1, 1, 1)), _extent((4, 5, 1), (6, 6, 2))) == pytest.approx(5.0)

    def test_union(self):
        lo, hi = aabb([_box((0, 0, 0), (1, 1, 1)), _box((5, -2, 0), (6, 0, 9))])
        assert lo == pytest.approx((0, -2, 0))
        assert hi == pytest.approx((6, 1, 9))

    def test_grow(self):
        lo, hi = aabb([_box((0, 0, 0), (1, 1, 1))], grow=10)
        assert lo == pytest.approx((-10, -10, -10))
        assert hi == pytest.approx((11, 11, 11))


class TestSides:
    def test_slab_above_wall(self):
        wall = _box((0, -100, 0), (6000, 100, 3000))
        slab = _box((1000, -80, 3000), (2200, 5000, 3265))
        assert sides([wall], [slab], 1.0) == ["above"]

    def test_diagonal_neighbour_has_two_sides(self):
        a = _box((0, 0, 0), (10, 10, 10))
        b = _box((20, 20, 0), (30, 30, 10))
        assert sides([a], [b], 1.0) == ["+X", "+Y"]

    def test_overlapping_extent_has_no_side(self):
        a = _box((0, 0, 0), (10, 10, 10))
        b = _box((5, 5, 5), (15, 15, 15))
        assert sides([a], [b], 1.0) == []

    def test_union_of_source_boxes(self):
        # The second source box reaches past the neighbour in X, so +X no longer holds
        a = _box((0, 0, 0), (10, 10, 10))
        leg = _box((0, 20, 0), (40, 30, 10))
        b = _box((20, 0, 0), (30, 10, 10))
        assert sides([a], [b], 1.0) == ["+X"]
        assert sides([a, leg], [b], 1.0) == []


class TestRankedAxes:
    def test_order_by_extent(self):
        axes, extents = ranked_axes(_box((0, -100, 0), (6000, 100, 3000)))
        assert axes[0] == pytest.approx(X)
        assert axes[2] == pytest.approx(Y)
        assert extents == pytest.approx((6000, 3000, 200))

    def test_equal_extents_keep_coordinate_order(self):
        axes, extents = ranked_axes(_box((0, 0, 0), (10, 10, 10)))
        assert axes == pytest.approx(np.eye(3))
        assert extents == pytest.approx((10, 10, 10))


class TestAxisOverlap:
    def test_bearing_on_wall_rotated_in_plan(self):
        u, v = _plan_axes(30)
        wall = _box((0, -100, 0), (6000, 100, 3000), axis_x=u, axis_y=v)
        slab = _box((1000, -80, 3000), (2200, 5000, 3265), axis_x=u, axis_y=v)
        assert sides([wall], [slab], 1.0) == ["above"]
        overlap = axis_overlap(wall, [wall], [slab])
        assert overlap["thickness"] == pytest.approx(180.0)
        assert overlap["length"] == pytest.approx(1200.0)
        assert overlap["width"] == pytest.approx(0.0, abs=1e-6)

    def test_ties_still_give_three_values(self):
        cube = _box((0, 0, 0), (10, 10, 10))
        assert set(axis_overlap(cube, [cube], [cube])) == {"length", "width", "thickness"}


class TestOrientation:
    def test_parallel_beams(self):
        a = _box((0, -100, 0), (5000, 100, 400))
        b = _box((0, 900, 0), (5000, 1100, 400))
        result = orientation(a, b, 1.0, 1.0)
        assert result["length"] == {"angle_deg": pytest.approx(0.0), "label": "parallel"}

    def test_wall_panel_under_slab(self):
        u, v = _plan_axes(30)
        wall = _box((0, -100, 0), (6000, 100, 3000), axis_x=u, axis_y=v)
        slab = _box((1000, -80, 3000), (2200, 5000, 3265), axis_x=u, axis_y=v)
        result = orientation(wall, slab, 1.0, 1.0)
        assert result["length"]["label"] == "perpendicular"
        assert result["thickness"]["label"] == "perpendicular"

    def test_square_column_has_no_thickness_comparison(self):
        column = _box((-150, -150, 0), (150, 150, 3000))
        slab = _box((-2000, -2000, 3000), (3000, 2000, 3265))
        result = orientation(column, slab, 1.0, 1.0)
        assert result["thickness"] is None
        assert result["length"]["label"] == "perpendicular"

    def test_square_plate_has_no_length_comparison(self):
        plate = _box((0, 0, 0), (2000, 2000, 200))
        beam = _box((0, -100, 0), (5000, 100, 400))
        assert orientation(plate, beam, 1.0, 1.0)["length"] is None

    def test_skew_angle_is_rounded_after_labelling(self):
        x, y = _plan_axes(30.04)
        a = _box((0, -100, 0), (5000, 100, 400))
        b = _box((0, -100, 0), (5000, 100, 400), axis_x=x, axis_y=y)
        result = orientation(a, b, 1.0, 1.0)
        assert result["length"] == {"angle_deg": 30.0, "label": "skew"}

    def test_reversed_axes_still_parallel(self):
        a = _box((0, -100, 0), (5000, 100, 400))
        b = _box((0, -100, 0), (5000, 100, 400), axis_x=(-1.0, 0.0, 0.0), axis_y=(0.0, -1.0, 0.0))
        assert orientation(a, b, 1.0, 1.0)["length"]["label"] == "parallel"

    @pytest.mark.parametrize("angle, expected", [(0.0, "parallel"), (1.0, "parallel"), (45.0, "skew"), (89.0, "perpendicular"), (90.0, "perpendicular")])
    def test_angle_label(self, angle, expected):
        assert angle_label(angle, 1.0) == expected


class TestSearchExtents:
    def test_axis_aligned_box_keeps_one_extent(self):
        box = _box((0, -100, 0), (6000, 100, 3000))
        extents = search_extents(box, 100)
        assert len(extents) == 1
        lo, hi = extents[0]
        assert lo == pytest.approx((-100, -200, -100))
        assert hi == pytest.approx((6100, 200, 3100))

    def test_rotated_beam_is_cut_into_tight_pieces(self):
        x, y = _plan_axes(45)
        beam = _box((0, -40, -40), (10000, 40, 40), axis_x=x, axis_y=y)
        extents = search_extents(beam, 100)
        single_lo, single_hi = aabb([beam], 100)
        single_volume = float(np.prod(single_hi - single_lo))
        assert 1 < len(extents) <= 16
        assert sum(float(np.prod(hi - lo)) for lo, hi in extents) < single_volume / 5

    def test_pieces_cover_everything_within_the_radius(self):
        x, y = _plan_axes(30)
        beam = _box((0, -40, -40), (8000, 40, 40), axis_x=x, axis_y=y)
        grow = 100
        rng = np.random.default_rng(1)
        extents = search_extents(beam, grow)
        # Points on the beam's surface pushed outwards by just under `grow`
        local = rng.uniform(-1, 1, size=(2000, 3)) * beam.half
        axis = rng.integers(0, 3, size=2000)
        local[np.arange(2000), axis] = np.sign(local[np.arange(2000), axis]) * (beam.half[axis] + grow * 0.99)
        points = beam.center + local @ beam.axes
        inside = np.zeros(len(points), dtype=bool)
        for lo, hi in extents:
            inside |= np.all((points >= lo) & (points <= hi), axis=1)
        assert inside.all()


class TestSmallerBox:
    def test_global_box_wins_for_a_part_whose_own_axes_do_not_fit(self):
        # A bent PolyBeam: its own-axis box follows the first segment and is far too large
        x, y = _plan_axes(40)
        own = _box((0, -800, 0), (2500, 800, 2900), axis_x=x, axis_y=y)
        global_box = _box((0, 0, 0), (120, 190, 2900))
        assert smaller_box(own, global_box) is global_box

    def test_own_box_wins_for_a_rotated_straight_member(self):
        x, y = _plan_axes(45)
        own = _box((0, -40, -40), (10000, 40, 40), axis_x=x, axis_y=y)
        lo, hi = aabb([own])
        global_box = _box(tuple(lo), tuple(hi))
        assert smaller_box(own, global_box) is own

    def test_tie_keeps_the_first(self):
        a = _box((0, 0, 0), (10, 10, 10))
        b = _box((0, 0, 0), (10, 10, 10))
        assert smaller_box(a, b) is a


class TestSectionCutAt:
    # Real solid of a test wall in its front view: a 30 mm end cut moves the far edge to -5460
    WALL = BBox(-5460.0, -1590.0, 120.0, 1590.0)
    START = (120.0, -1590.0)
    END = (-5490.0, -1590.0)

    @pytest.mark.parametrize(
        ("direction", "anchor", "offset", "expected"),
        [
            ("right", "start", 0.0, (120.0, 0.0)),
            ("right", "start", 300.0, (-180.0, 0.0)),
            ("left", "end", 300.0, (-5160.0, 0.0)),
            ("down", "start", 300.0, (-2670.0, -1290.0)),
            ("up", "end", 300.0, (-2670.0, 1290.0)),
        ],
    )
    def test_measures_from_real_edges(self, direction, anchor, offset, expected):
        point, note = section_cut_at(self.START, self.END, self.WALL, direction, anchor, offset)
        assert point == pytest.approx(expected)
        assert note is None

    def test_part_along_the_axis_uses_its_run(self):
        # The start point sits nearer the high edge, but the part runs upward from it
        box = BBox(0.0, 0.0, 100.0, 1000.0)
        point, _ = section_cut_at((50.0, 900.0), (50.0, 2000.0), box, "down", "start", 0.0)
        assert point == pytest.approx((50.0, 0.0))

    def test_start_in_the_middle_counts_from_the_low_edge_with_a_note(self):
        point, note = section_cut_at((0.0, 0.0), (5.0, 0.0), BBox(-10.0, -10.0, 10.0, 10.0), "up", "start", 2.0)
        assert point == pytest.approx((0.0, -8.0))
        assert note is not None

    def test_no_start_point_counts_from_the_low_edge_with_a_note(self):
        point, note = section_cut_at(None, None, self.WALL, "right", "end", 0.0)
        assert point == pytest.approx((120.0, 0.0))
        assert note is not None

    @pytest.mark.parametrize("offset", [-1.0, 5580.1])
    def test_offset_outside_the_part_raises(self, offset):
        with pytest.raises(ValueError):
            section_cut_at(self.START, self.END, self.WALL, "right", "start", offset)


class TestSectionCutPoints:
    PANEL = BBox(-5490.0, -1590.0, 120.0, 1590.0)

    def test_right_matches_live_tekla_mark(self):
        # Measured on a real cast unit drawing: this cut made a section looking right
        left, right = section_cut_points((120.0, -1590.0), "right", self.PANEL, 150.0)
        assert left == (120.0, 1740.0)
        assert right == (120.0, -1740.0)

    def test_down_matches_existing_mark_order(self):
        # Existing mark '2' runs from high X to low X and looks down
        left, right = section_cut_points((0.0, 0.0), "down", self.PANEL, 0.0)
        assert left[0] > right[0]
        assert left[1] == right[1] == 0.0

    @pytest.mark.parametrize("direction", ["left", "right", "up", "down"])
    def test_look_is_left_to_right_turned_counter_clockwise(self, direction):
        left, right = section_cut_points((100.0, 200.0), direction, self.PANEL, 150.0)
        dx, dy = right[0] - left[0], right[1] - left[1]
        length = math.hypot(dx, dy)
        assert (-dy / length, dx / length) == pytest.approx(SECTION_LOOK[direction])

    @pytest.mark.parametrize("direction", ["left", "right"])
    def test_vertical_cut_spans_part_and_margin(self, direction):
        left, right = section_cut_points((100.0, 200.0), direction, self.PANEL, 150.0)
        assert left[0] == right[0] == 100.0
        assert sorted((left[1], right[1])) == [-1740.0, 1740.0]

    @pytest.mark.parametrize("direction", ["up", "down"])
    def test_horizontal_cut_spans_part_and_margin(self, direction):
        left, right = section_cut_points((100.0, 200.0), direction, self.PANEL, 150.0)
        assert left[1] == right[1] == 200.0
        assert sorted((left[0], right[0])) == [-5640.0, 270.0]


class TestBesideOffset:
    PARENT = BBox(0.0, 0.0, 100.0, 50.0)
    CHILD = BBox(500.0, 500.0, 520.0, 560.0)

    @pytest.mark.parametrize(
        ("direction", "expected"),
        [
            ("right", BBox(110.0, 500.0, 130.0, 560.0)),
            ("left", BBox(-30.0, 500.0, -10.0, 560.0)),
            ("up", BBox(500.0, 60.0, 520.0, 120.0)),
            ("down", BBox(500.0, -70.0, 520.0, -10.0)),
        ],
    )
    def test_moves_only_the_direction_axis(self, direction, expected):
        dx, dy = beside_offset(self.PARENT, self.CHILD, direction, 10.0)
        moved = BBox(self.CHILD.xmin + dx, self.CHILD.ymin + dy, self.CHILD.xmax + dx, self.CHILD.ymax + dy)
        assert moved == pytest.approx(expected)


class TestResolveSectionDirection:
    @pytest.mark.parametrize(("cut", "expected"), [("vertical", "right"), ("horizontal", "down")])
    def test_default_side(self, cut, expected):
        assert resolve_section_direction(cut, None) == expected

    @pytest.mark.parametrize(("cut", "direction"), [("vertical", "left"), ("horizontal", "up")])
    def test_override_kept(self, cut, direction):
        assert resolve_section_direction(cut, direction) == direction

    @pytest.mark.parametrize(("cut", "direction"), [("vertical", "up"), ("horizontal", "right")])
    def test_direction_must_fit_cut(self, cut, direction):
        with pytest.raises(ValueError):
            resolve_section_direction(cut, direction)


class TestPushClear:
    CHILD = BBox(110.0, 0.0, 130.0, 50.0)

    def test_free_spot_stays(self):
        assert push_clear(self.CHILD, [BBox(0.0, 100.0, 50.0, 150.0)], "right", 10.0) == (0.0, 0.0)

    def test_moves_past_earlier_section(self):
        # A section already sits where the new one landed, so the new one goes past it
        assert push_clear(self.CHILD, [BBox(110.0, 0.0, 130.0, 50.0)], "right", 10.0) == pytest.approx((30.0, 0.0))

    def test_moves_past_a_chain(self):
        others = [BBox(110.0, 0.0, 130.0, 50.0), BBox(140.0, 0.0, 170.0, 50.0)]
        assert push_clear(self.CHILD, others, "right", 10.0) == pytest.approx((70.0, 0.0))

    def test_moves_down(self):
        child = BBox(0.0, -60.0, 100.0, -10.0)
        assert push_clear(child, [BBox(0.0, -60.0, 100.0, -10.0)], "down", 10.0) == pytest.approx((0.0, -60.0))


class TestJoinSectionGroup:
    # Layout measured on a real cast unit drawing: Tekla put its sections well to the right of the front view
    FRONT = BBox(-430.4, 952.7, -66.4, 1197.7)

    def test_vertical_joins_the_row_on_its_side(self):
        child = BBox(-56.4, 984.0, 2.8, 1205.3)
        (dx, dy), side = join_section_group(child, [BBox(231.5, 1117.6, 289.6, 1179.4)], self.FRONT, "vertical", 10.0)
        assert side == "right"
        assert (child.xmin + dx, dy) == pytest.approx((299.6, 0.0))

    def test_vertical_group_on_the_left(self):
        child = BBox(0.0, 0.0, 50.0, 100.0)
        (dx, _), side = join_section_group(child, [BBox(-700.0, 0.0, -650.0, 100.0)], self.FRONT, "vertical", 10.0)
        assert side == "left"
        assert child.xmax + dx == pytest.approx(-710.0)

    def test_horizontal_stacks_below_the_lowest(self):
        child = BBox(-394.5, 876.6, -70.3, 942.7)
        group = [BBox(136.0, 1032.0, 423.0, 1055.8), BBox(-2.3, 839.9, 287.9, 870.9)]
        (dx, dy), side = join_section_group(child, group, self.FRONT, "horizontal", 10.0)
        assert side == "down"
        assert (child.xmin + dx, child.ymax + dy) == pytest.approx((-2.3, 829.9))

    def test_horizontal_above_stacks_upward(self):
        child = BBox(0.0, 0.0, 100.0, 30.0)
        group = [BBox(-400.0, 1250.0, -100.0, 1280.0), BBox(-380.0, 1300.0, -90.0, 1330.0)]
        (dx, dy), side = join_section_group(child, group, self.FRONT, "horizontal", 10.0)
        assert side == "up"
        assert (child.xmin + dx, child.ymin + dy) == pytest.approx((-380.0, 1340.0))


class TestAlignedWith:
    def test_same_axes(self):
        assert _box((0, 0, 0), (1, 1, 1)).aligned_with(X, Y)

    def test_swapped_and_flipped_axes(self):
        # A front view looks along the box: view X is box Y, view Y is box Z
        assert _box((0, 0, 0), (1, 1, 1)).aligned_with((0.0, -1.0, 0.0), (0.0, 0.0, 1.0))

    def test_rotated_in_plan(self):
        axis_x, axis_y = _plan_axes(30.0)
        assert not _box((0, 0, 0), (1, 1, 1), axis_x=axis_x, axis_y=axis_y).aligned_with(X, Y)

    def test_within_tolerance(self):
        axis_x, axis_y = _plan_axes(0.001)
        assert _box((0, 0, 0), (1, 1, 1), axis_x=axis_x, axis_y=axis_y).aligned_with(X, Y)

    def test_small_skew_is_not_aligned(self):
        # 0.5 degrees would move the cut about 2 mm on a 200 mm wall, so the vertices must be read
        axis_x, axis_y = _plan_axes(0.5)
        assert not _box((0, 0, 0), (1, 1, 1), axis_x=axis_x, axis_y=axis_y).aligned_with(X, Y)


class TestPointsReachBox:
    BOX = ((0.0, 0.0, -500.0), (1000.0, 1000.0, 500.0))

    @pytest.mark.parametrize(
        "points, expected",
        [
            ([(100, 100, 0), (200, 200, 100)], True),
            # Larger than the box on every side
            ([(-50, -50, -900), (2000, 2000, 900)], True),
            # Beside the box in plan
            ([(1200, 100, 0), (1500, 200, 0)], False),
            # Right extent but behind the view depth
            ([(100, 100, 600), (200, 200, 900)], False),
            # Touching the edge only
            ([(1000, 100, 0), (1100, 200, 0)], False),
        ],
    )
    def test_overlap(self, points, expected):
        assert points_reach_box(points, *self.BOX) is expected


class TestSticksOut:
    SHEET = BBox(0.0, 0.0, 420.0, 1188.0)

    @pytest.mark.parametrize(
        "frame, expected",
        [
            (BBox(10.0, 10.0, 400.0, 1100.0), False),
            (BBox(0.0, 0.0, 420.0, 1188.0), False),
            # Measured: a section pushed past the right edge of an A-size sheet
            (BBox(433.0, 1010.5, 458.9, 1151.5), True),
            (BBox(-5.0, 500.0, 50.0, 600.0), True),
        ],
    )
    def test_frame_on_sheet(self, frame, expected):
        assert sticks_out(frame, self.SHEET) is expected


class TestFindBoxOverlaps:
    def test_lists_every_box_a_key_overlaps(self):
        boxes = {
            "moved": BBox(0, 0, 100, 50),
            "a": BBox(90, 10, 150, 40),
            "b": BBox(-20, 40, 10, 80),
            "far": BBox(500, 500, 600, 600),
        }
        assert find_box_overlaps(["moved"], boxes) == {"moved": ["a", "b"]}

    def test_key_without_overlap_is_omitted(self):
        boxes = {"moved": BBox(0, 0, 10, 10), "far": BBox(50, 50, 60, 60)}
        assert find_box_overlaps(["moved"], boxes) == {}

    def test_touching_edges_do_not_overlap(self):
        # A section placed flush against its neighbour is not on top of it
        boxes = {"moved": BBox(0, 0, 10, 10), "right": BBox(10, 0, 20, 10), "above": BBox(0, 10, 10, 20)}
        assert find_box_overlaps(["moved"], boxes) == {}

    def test_box_does_not_overlap_itself(self):
        assert find_box_overlaps(["only"], {"only": BBox(0, 0, 10, 10)}) == {}

    def test_two_moved_boxes_report_each_other(self):
        boxes = {"s1": BBox(0, 0, 10, 10), "s2": BBox(5, 5, 15, 15)}
        assert find_box_overlaps(["s1", "s2"], boxes) == {"s1": ["s2"], "s2": ["s1"]}


# Edits of existing elements
_SQUARE = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), (1000.0, 1000.0, 0.0), (0.0, 1000.0, 0.0)]


class TestShiftedEnds:
    @pytest.mark.parametrize(
        "start_offset, end_offset, expected",
        [
            (None, (0.0, 0.0, 50.0), ((0.0, 0.0, 0.0), (0.0, 0.0, 3050.0))),
            ((0.0, 0.0, -100.0), None, ((0.0, 0.0, -100.0), (0.0, 0.0, 3000.0))),
            (None, (0.0, 0.0, -500.0), ((0.0, 0.0, 0.0), (0.0, 0.0, 2500.0))),
            ((10.0, 20.0, 0.0), (-10.0, 0.0, 5.0), ((10.0, 20.0, 0.0), (-10.0, 0.0, 3005.0))),
            (None, None, ((0.0, 0.0, 0.0), (0.0, 0.0, 3000.0))),
        ],
    )
    def test_displaces_the_given_ends(self, start_offset, end_offset, expected):
        assert shifted_ends((0.0, 0.0, 0.0), (0.0, 0.0, 3000.0), start_offset, end_offset) == expected

    def test_rejects_zero_length(self):
        with pytest.raises(ValueError, match="length"):
            shifted_ends((0.0, 0.0, 0.0), (0.0, 0.0, 3000.0), None, (0.0, 0.0, -3000.0))

    def test_a_sideways_move_is_not_called_a_reversal(self):
        with pytest.raises(ValueError, match="turn by 90 degrees"):
            shifted_ends((0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), None, (-1000.0, 1000.0, 0.0))

    def test_rejects_an_end_moved_past_the_other(self):
        with pytest.raises(ValueError, match="turn by 90 degrees"):
            shifted_ends((0.0, 0.0, 0.0), (0.0, 0.0, 3000.0), None, (0.0, 0.0, -3500.0))


class TestEditedContour:
    def test_no_edits_keeps_the_contour(self):
        assert edited_contour(_SQUARE, [], [], []) == [(i, p) for i, p in enumerate(_SQUARE)]

    def test_moves_a_point(self):
        edited = edited_contour(_SQUARE, [(2, (300.0, 0.0, 0.0))], [], [])
        assert edited[2] == (2, (1300.0, 1000.0, 0.0))
        assert [p for _, p in edited][:2] == _SQUARE[:2]

    def test_moving_two_neighbours_extends_the_edge(self):
        edited = edited_contour(_SQUARE, [(1, (500.0, 0.0, 0.0)), (2, (500.0, 0.0, 0.0))], [], [])
        assert [p for _, p in edited] == [(0.0, 0.0, 0.0), (1500.0, 0.0, 0.0), (1500.0, 1000.0, 0.0), (0.0, 1000.0, 0.0)]

    def test_removes_a_point(self):
        edited = edited_contour(_SQUARE, [], [3], [])
        assert [s for s, _ in edited] == [0, 1, 2]

    def test_inserts_after_a_point_and_marks_it_new(self):
        edited = edited_contour(_SQUARE, [], [], [(0, (500.0, 200.0, 0.0))])
        assert [s for s, _ in edited] == [0, None, 1, 2, 3]
        assert edited[1][1] == (500.0, 200.0, 0.0)

    def test_inserts_after_the_last_point(self):
        edited = edited_contour(_SQUARE, [], [], [(3, (200.0, 500.0, 0.0))])
        assert [s for s, _ in edited] == [0, 1, 2, 3, None]

    def test_inserts_after_a_removed_point(self):
        edited = edited_contour(_SQUARE, [], [1], [(1, (600.0, 100.0, 0.0))])
        assert [s for s, _ in edited] == [0, None, 2, 3]

    def test_keeps_several_inserts_after_the_same_point_in_order(self):
        edited = edited_contour(_SQUARE, [], [], [(0, (300.0, 100.0, 0.0)), (0, (700.0, 100.0, 0.0))])
        assert [p[0] for _, p in edited[:4]] == [0.0, 300.0, 700.0, 1000.0]

    def test_indices_refer_to_the_current_contour(self):
        # Removing point 0 does not renumber the move of point 3
        edited = edited_contour(_SQUARE, [(3, (0.0, 50.0, 0.0))], [0], [])
        assert edited[-1] == (3, (0.0, 1050.0, 0.0))

    @pytest.mark.parametrize("moves, removes, inserts", [([(4, (1.0, 0.0, 0.0))], [], []), ([], [-1], []), ([], [], [(9, (0.0, 0.0, 0.0))])])
    def test_rejects_an_index_out_of_range(self, moves, removes, inserts):
        with pytest.raises(ValueError, match="out of range"):
            edited_contour(_SQUARE, moves, removes, inserts)

    def test_rejects_leaving_fewer_than_three_points(self):
        with pytest.raises(ValueError, match="at least 3"):
            edited_contour(_SQUARE, [], [0, 1], [])

    def test_rejects_a_point_moved_and_removed(self):
        with pytest.raises(ValueError, match="moved and removed"):
            edited_contour(_SQUARE, [(1, (1.0, 0.0, 0.0))], [1], [])

    def test_rejects_a_point_removed_twice(self):
        with pytest.raises(ValueError, match="remove more than once"):
            edited_contour(_SQUARE, [], [1, 1], [])

    def test_rejects_a_point_moved_twice(self):
        with pytest.raises(ValueError, match="move more than once"):
            edited_contour(_SQUARE, [(1, (1.0, 0.0, 0.0)), (1, (2.0, 0.0, 0.0))], [], [])

    def test_rejects_a_collapsed_edge(self):
        with pytest.raises(ValueError, match="edge shorter"):
            edited_contour(_SQUARE, [(1, (-1000.0, 0.0, 0.0))], [], [])

    def test_rejects_two_points_meeting_without_being_neighbours(self):
        # Point 1 lands on point 3, so the contour pinches into a spike
        with pytest.raises(ValueError, match="apart"):
            edited_contour(_SQUARE, [(1, (-1000.0, 1000.0, 0.0))], [], [])

    def test_rejects_a_point_off_the_plane(self):
        with pytest.raises(ValueError, match="off the plane"):
            edited_contour(_SQUARE, [(2, (0.0, 0.0, 300.0))], [], [])

    def test_rejects_an_inserted_point_off_the_plane(self):
        with pytest.raises(ValueError, match="off the plane"):
            edited_contour(_SQUARE, [], [], [(0, (500.0, 200.0, 250.0))])

    def test_the_off_plane_message_states_the_limit(self):
        with pytest.raises(ValueError, match=r"5\.5 mm off the plane.*limit 1 mm"):
            edited_contour(_SQUARE, [(2, (0.0, 0.0, 5.5))], [], [])

    def test_rejects_tilting_a_triangle(self):
        # Any 3 points are coplanar, so only the plane of the current contour can catch this
        triangle = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), (0.0, 1000.0, 0.0)]
        with pytest.raises(ValueError, match="off the plane"):
            edited_contour(triangle, [(2, (0.0, 0.0, 200.0))], [], [])

    def test_accepts_edits_of_a_tilted_plate(self):
        tilted = [(0.0, 0.0, 0.0), (1000.0, 0.0, 500.0), (1000.0, 1000.0, 500.0), (0.0, 1000.0, 0.0)]
        edited = edited_contour(tilted, [(1, (200.0, 0.0, 100.0)), (2, (200.0, 0.0, 100.0))], [], [])
        assert edited[1] == (1, (1200.0, 0.0, 600.0))

    def test_rejects_a_bow_tie(self):
        # Swapping two corners crosses the edges, which also cancels the area normal
        with pytest.raises(ValueError, match="cross itself"):
            edited_contour(_SQUARE, [(1, (0.0, 1000.0, 0.0)), (2, (0.0, -1000.0, 0.0))], [], [])

    def test_keeps_a_contact_the_plate_already_had(self):
        # The vertex (2000, 0) lies on the edge (0, 0)-(4000, 0), an unrelated corner can still be moved
        pinched = [(0.0, 0.0, 0.0), (4000.0, 0.0, 0.0), (4000.0, 1000.0, 0.0), (2000.0, 0.0, 0.0), (0.0, 1000.0, 0.0)]
        edited = edited_contour(pinched, [(4, (0.0, 10.0, 0.0))], [], [])
        assert edited[4] == (4, (0.0, 1010.0, 0.0))

    def test_rejects_an_edit_that_turns_a_contact_into_a_crossing(self):
        pinched = [(0.0, 0.0, 0.0), (4000.0, 0.0, 0.0), (4000.0, 1000.0, 0.0), (2000.0, 0.0, 0.0), (0.0, 1000.0, 0.0)]
        with pytest.raises(ValueError, match="cross itself"):
            edited_contour(pinched, [(3, (0.0, -300.0, 0.0))], [], [])

    def test_rejects_an_edit_that_lays_an_edge_over_a_touching_one(self):
        pinched = [(0.0, 0.0, 0.0), (4000.0, 0.0, 0.0), (4000.0, 1000.0, 0.0), (2000.0, 0.0, 0.0), (0.0, 1000.0, 0.0)]
        with pytest.raises(ValueError, match="cross itself"):
            edited_contour(pinched, [(4, (500.0, -1000.0, 0.0))], [], [])

    def test_rejects_an_inserted_point_that_makes_edges_cross(self):
        with pytest.raises(ValueError, match="cross itself"):
            edited_contour(_SQUARE, [], [], [(0, (1500.0, 500.0, 0.0))])

    def test_rejects_a_contour_with_no_area(self):
        line = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), (2000.0, 0.0, 0.0)]
        with pytest.raises(ValueError, match="no area"):
            edited_contour(line, [(1, (0.0, 0.0, 0.0))], [], [])

    def test_edits_a_plate_that_is_already_slightly_warped(self):
        # 2 mm of warp on one corner must not stop an in-plane move of another corner
        warped = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), (1000.0, 1000.0, 0.0), (0.0, 1000.0, 2.0)]
        assert len(edited_contour(warped, [(1, (100.0, 0.0, 0.0))], [], [])) == 4

    def test_edits_a_plate_that_has_a_short_edge_elsewhere(self):
        pinched = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), (1000.0, 0.5, 0.0), (1000.0, 1000.0, 0.0), (0.0, 1000.0, 0.0)]
        assert len(edited_contour(pinched, [(0, (-100.0, 0.0, 0.0))], [], [])) == 5
