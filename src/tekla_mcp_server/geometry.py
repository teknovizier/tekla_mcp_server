"""
Pure geometry helpers: 2D boxes and segments for drawings, 3D oriented boxes for the model.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import numpy.typing as npt

EPSILON = 0.0001  # near-zero threshold

# 2D: drawing sheets and views


class BBox(tuple):
    """
    Axis-aligned 2D bounding box.

    Stores (xmin, ymin, xmax, ymax) and provides geometric analysis methods.
    Subclasses tuple so it is JSON-serialisable and supports unpacking.
    """

    def __new__(cls, xmin: float, ymin: float, xmax: float, ymax: float) -> BBox:
        """
        Create a bounding box from its extents.

        Args:
            xmin: Minimum X
            ymin: Minimum Y
            xmax: Maximum X
            ymax: Maximum Y

        Returns:
            New `BBox`
        """
        return tuple.__new__(cls, (xmin, ymin, xmax, ymax))

    @property
    def xmin(self) -> float:
        """Minimum X coordinate."""
        return self[0]

    @property
    def ymin(self) -> float:
        """Minimum Y coordinate."""
        return self[1]

    @property
    def xmax(self) -> float:
        """Maximum X coordinate."""
        return self[2]

    @property
    def ymax(self) -> float:
        """Maximum Y coordinate."""
        return self[3]

    @property
    def width(self) -> float:
        """Width along X axis (xmax - xmin)."""
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        """Height along Y axis (ymax - ymin)."""
        return self.ymax - self.ymin

    @property
    def cx(self) -> float:
        """Center X coordinate."""
        return (self.xmin + self.xmax) / 2

    @property
    def cy(self) -> float:
        """Center Y coordinate."""
        return (self.ymin + self.ymax) / 2

    @property
    def area(self) -> float:
        """Bounding box area."""
        return self.width * self.height

    @staticmethod
    def from_points(points: list[tuple[float, float]]) -> BBox:
        """
        Compute the tight axis-aligned bounding box enclosing all given points.

        Args:
            points: List of (x, y) coordinates.

        Returns:
            BBox covering all points.
        """
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return BBox(min(xs), min(ys), max(xs), max(ys))

    def overlaps(self, other: BBox) -> bool:
        """
        Check whether two axis-aligned rectangles intersect.

        Args:
            other: Another bounding box.

        Returns:
            True if the rectangles overlap.
        """
        return self.xmin < other.xmax and other.xmin < self.xmax and self.ymin < other.ymax and other.ymin < self.ymax

    def contains_point(self, x: float, y: float) -> bool:
        """
        Check if a point is inside this bounding box (inclusive).

        Args:
            x: X coordinate.
            y: Y coordinate.

        Returns:
            True if the point lies within the box.
        """
        return self.xmin <= x <= self.xmax and self.ymin <= y <= self.ymax

    def inset(self, pad: float) -> BBox:
        """
        Shrink the bounding box inward by `pad` on every side.

        Each axis is handled independently: an axis too narrow to absorb the padding
        collapses to its own center, while the other keeps its extent. Collapsing both
        axes together would reduce a long, thin box - a narrow view frame, say - to a
        single point, hiding it from every check that works on the inset frame.

        Args:
            pad: Distance to inset from each edge.

        Returns:
            A new inset BBox.
        """
        if self.width <= 2 * pad:
            x0 = x1 = self.cx
        else:
            x0, x1 = self.xmin + pad, self.xmax - pad
        if self.height <= 2 * pad:
            y0 = y1 = self.cy
        else:
            y0, y1 = self.ymin + pad, self.ymax - pad
        return BBox(x0, y0, x1, y1)

    def intersection(self, other: BBox) -> BBox | None:
        """
        Return the overlapping region of two bounding boxes.

        Args:
            other: Another bounding box.

        Returns:
            The intersection BBox, or None if they do not overlap.
        """
        ox0 = max(self.xmin, other.xmin)
        oy0 = max(self.ymin, other.ymin)
        ox1 = min(self.xmax, other.xmax)
        oy1 = min(self.ymax, other.ymax)
        if ox0 <= ox1 and oy0 <= oy1:
            return BBox(ox0, oy0, ox1, oy1)
        return None

    def union(self, other: BBox) -> BBox:
        """
        Return the minimal BBox that encloses both input boxes.

        Args:
            other: Another bounding box.

        Returns:
            The union BBox.
        """
        return BBox(
            min(self.xmin, other.xmin),
            min(self.ymin, other.ymin),
            max(self.xmax, other.xmax),
            max(self.ymax, other.ymax),
        )

    def gap(self, other: BBox) -> float:
        """
        Euclidean gap between two bounding boxes.

        Args:
            other: Another bounding box.

        Returns:
            Distance between the boxes, 0.0 if they overlap or touch.
        """
        dx = max(other.xmin - self.xmax, self.xmin - other.xmax, 0.0)
        dy = max(other.ymin - self.ymax, self.ymin - other.ymax, 0.0)
        return math.hypot(dx, dy)


def find_box_overlaps(keys: Iterable[str], boxes: Mapping[str, BBox]) -> dict[str, list[str]]:
    """
    Find the other boxes that each given box overlaps.

    Boxes that only touch along an edge do not count as overlapping.

    Args:
        keys: Keys in `boxes` to check.
        boxes: All boxes by key, including the ones named in `keys`.

    Returns:
        Dict of key -> keys of the boxes it overlaps, in `boxes` order. Keys
        without any overlap are omitted.
    """
    result: dict[str, list[str]] = {}
    for key in keys:
        hits = [other for other, box in boxes.items() if other != key and boxes[key].overlaps(box)]
        if hits:
            result[key] = hits
    return result


class Segment(tuple):
    """
    2D line segment from (x0, y0) to (x1, y1).

    Subclasses tuple so it is JSON-serialisable and supports unpacking.
    """

    def __new__(cls, x0: float, y0: float, x1: float, y1: float) -> Segment:
        """
        Create a segment from its endpoints.

        Args:
            x0: Start X
            y0: Start Y
            x1: End X
            y1: End Y

        Returns:
            New `Segment`
        """
        return tuple.__new__(cls, ((x0, y0), (x1, y1)))


# Section cuts in a drawing view, all values in view coordinates (model mm)

SectionDirection = Literal["left", "right", "up", "down"]

# Unit vector a section looks along, which is also the way its arrows point
SECTION_LOOK: dict[str, tuple[float, float]] = {"right": (1.0, 0.0), "left": (-1.0, 0.0), "up": (0.0, 1.0), "down": (0.0, -1.0)}

SectionCut = Literal["vertical", "horizontal"]

# Default arrow side per cut, matching the sections Tekla creates automatically in precast drawings
DEFAULT_SECTION_DIRECTION: dict[str, SectionDirection] = {"vertical": "right", "horizontal": "down"}


def resolve_section_direction(cut: SectionCut, direction: SectionDirection | None) -> SectionDirection:
    """
    Return the arrow direction for a cut, the default side when none is given.

    Args:
        cut: Orientation of the cut line in the view
        direction: Arrow direction asked for, or None for the default

    Returns:
        The arrow direction

    Raises:
        ValueError: If `direction` does not fit `cut`, such as 'up' for a vertical cut
    """
    if direction is None:
        return DEFAULT_SECTION_DIRECTION[cut]
    if (SECTION_LOOK[direction][0] != 0) != (cut == "vertical"):
        raise ValueError(f"A {cut} cut cannot look '{direction}'. Use {'left or right' if cut == 'vertical' else 'up or down'}.")
    return direction


def section_cut_at(
    start: tuple[float, float] | None, end: tuple[float, float] | None, extent: BBox, direction: SectionDirection, anchor: Literal["start", "end"], offset: float
) -> tuple[tuple[float, float], str | None]:
    """
    Return a point the section cut passes through, measured from a real edge of the part.

    The cut moves along X for a vertical cut and along Y for a horizontal one. On that axis
    the part's projected outline has two edges. When the part runs mostly along that axis,
    the start edge is the one on the start point's side. Otherwise it is the edge nearer the
    start point. A part with no start and end point, or one whose start point lies midway,
    counts from the left or bottom edge and gets a note saying so. `offset` goes inward.

    Args:
        start: Part start point in the view, None for a part without one
        end: Part end point in the view, None for a part without one
        extent: Projected outline of the part's real solid in the view
        direction: Way the section arrows point
        anchor: Edge to measure from, the start or the end of the part
        offset: Distance inward from that edge

    Returns:
        (a point on the cut line, note when the start edge was a guess or None)

    Raises:
        ValueError: If `offset` is negative or puts the cut outside the part
    """
    axis = 0 if SECTION_LOOK[direction][0] != 0 else 1
    low, high = (extent.xmin, extent.xmax) if axis == 0 else (extent.ymin, extent.ymax)
    if offset < 0 or offset > high - low:
        raise ValueError(f"Offset {offset} is outside the part, which is {high - low:.1f} mm across the cut")
    note = None
    if start is None or end is None:
        start_is_low = True
        note = "The part has no start and end point, so 'start' is its left or bottom edge"
    elif abs(end[axis] - start[axis]) > abs(end[1 - axis] - start[1 - axis]):
        start_is_low = end[axis] > start[axis]
    else:
        to_low, to_high = abs(start[axis] - low), abs(start[axis] - high)
        start_is_low = to_low <= to_high
        if abs(to_low - to_high) <= EPSILON:
            note = "The part's start point is midway between its edges across this cut, so 'start' is its left or bottom edge"
    from_low = start_is_low == (anchor == "start")
    position = low + offset if from_low else high - offset
    return ((position, extent.cy) if axis == 0 else (extent.cx, position)), note


def section_cut_points(anchor: tuple[float, float], direction: SectionDirection, extent: BBox, margin: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """
    Return the left and right points of a section mark through `anchor`.

    The cut line runs perpendicular to `direction` across the whole `extent` plus
    `margin` on both ends. Tekla looks along the left-to-right line turned 90 degrees
    counter-clockwise, so the points are ordered to make the arrows point to `direction`.

    Args:
        anchor: Point the cut passes through
        direction: Way the section looks and its arrows point
        extent: Box the cut line must cross, usually the part in the view
        margin: Length the line sticks out past `extent` on each end

    Returns:
        (left_point, right_point) for `View.CreateSectionView`
    """
    look_x, look_y = SECTION_LOOK[direction]
    if look_x:
        # Vertical cut. Looking right puts the left point on top
        top, bottom = (anchor[0], extent.ymax + margin), (anchor[0], extent.ymin - margin)
        return (top, bottom) if look_x > 0 else (bottom, top)
    # Horizontal cut. Looking up puts the left point on the left
    west, east = (extent.xmin - margin, anchor[1]), (extent.xmax + margin, anchor[1])
    return (west, east) if look_y > 0 else (east, west)


def beside_offset(parent: BBox, child: BBox, direction: SectionDirection, gap: float) -> tuple[float, float]:
    """
    Return the shift that puts `child` next to `parent` on the `direction` side.

    Only the axis of `direction` moves. The other axis is left for projection alignment.

    Args:
        parent: Sheet box of the view the section was cut from
        child: Sheet box of the section view
        direction: Side to place the section on
        gap: Space between the two boxes

    Returns:
        (dx, dy) to add to the child view's origin
    """
    if direction == "right":
        return (parent.xmax + gap - child.xmin, 0.0)
    if direction == "left":
        return (parent.xmin - gap - child.xmax, 0.0)
    if direction == "up":
        return (0.0, parent.ymax + gap - child.ymin)
    return (0.0, parent.ymin - gap - child.ymax)


def push_clear(child: BBox, others: Sequence[BBox], direction: SectionDirection, gap: float) -> tuple[float, float]:
    """
    Return the shift that moves `child` outward on the `direction` side until it overlaps none of `others`.

    The child only moves away from the parent, past each box it hits, so the walk ends.

    Args:
        child: Sheet box of the new section view, already beside its parent
        others: Sheet boxes of the other views on the sheet
        direction: Side the child sits on, the way it moves
        gap: Space to leave after a box it moves past

    Returns:
        (dx, dy) to add to the child view's origin
    """
    dx = dy = 0.0
    while True:
        box = BBox(child.xmin + dx, child.ymin + dy, child.xmax + dx, child.ymax + dy)
        hit = next((o for o in others if box.overlaps(o)), None)
        if hit is None:
            return (dx, dy)
        step = beside_offset(hit, box, direction, gap)
        dx, dy = dx + step[0], dy + step[1]


def join_section_group(child: BBox, group: Sequence[BBox], parent: BBox, cut: SectionCut, gap: float) -> tuple[tuple[float, float], SectionDirection]:
    """
    Return the shift that puts a new section view next to the sections already cut from the same view.

    Vertical sections are tall, so they line up in a row on the side of the parent the group is on,
    and only X moves (projection alignment keeps Y). Horizontal sections are flat, so they stack in
    a column on the side of the parent the group is on, after its outermost view and left-aligned with it.

    Args:
        child: Sheet box of the new section view
        group: Sheet boxes of the existing sections with the same cut orientation, not empty
        parent: Sheet box of the view they were cut from
        cut: Orientation of the cut, the same for the whole group
        gap: Space between views

    Returns:
        ((dx, dy) to add to the child view's origin, side the group grows to)
    """
    union = group[0]
    for box in group[1:]:
        union = union.union(box)
    if cut == "vertical":
        side: SectionDirection = "right" if union.cx >= parent.cx else "left"
        dx, _ = beside_offset(union, child, side, gap)
        return ((dx, 0.0), side)
    if union.cy <= parent.cy:
        side = "down"
        outer = min(group, key=lambda b: b.ymin)
    else:
        side = "up"
        outer = max(group, key=lambda b: b.ymax)
    _, dy = beside_offset(union, child, side, gap)
    return ((outer.xmin - child.xmin, dy), side)


def sticks_out(inner: BBox, outer: BBox) -> bool:
    """
    Check whether a box reaches past any side of another, such as a view past the sheet.

    Args:
        inner: Box that should fit
        outer: Box it should fit in

    Returns:
        True if `inner` is not fully inside `outer`
    """
    return inner.xmin < outer.xmin or inner.ymin < outer.ymin or inner.xmax > outer.xmax or inner.ymax > outer.ymax


def points_reach_box(points: npt.ArrayLike, box_min: npt.ArrayLike, box_max: npt.ArrayLike) -> bool:
    """
    Check whether the bounding box of 3D points overlaps another axis-aligned box.

    Args:
        points: Points, shape (n, 3)
        box_min: Minimum corner of the box
        box_max: Maximum corner of the box

    Returns:
        True if the boxes overlap on every axis, touching does not count
    """
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    return bool(np.all(pts.min(axis=0) < np.asarray(box_max, dtype=float)) and np.all(pts.max(axis=0) > np.asarray(box_min, dtype=float)))


# 3D: oriented boxes for the model, all values in global mm

FloatArray = npt.NDArray[np.float64]
# Axis-aligned extent as (min corner, max corner)
Extent = tuple[FloatArray, FloatArray]

# Side names per global axis, (positive, negative)
SIDE_NAMES: tuple[tuple[str, str], ...] = (("+X", "-X"), ("+Y", "-Y"), ("above", "below"))
SIDE_ORDER = ("above", "below", "+X", "-X", "+Y", "-Y")
AXIS_NAMES = ("length", "width", "thickness")

Relation = Literal["boxes_overlap", "touching", "near"]

# Corner signs, row index bits are (x, y, z)
_CORNER_SIGNS = np.array(list(itertools.product((-1.0, 1.0), repeat=3)))
# An edge joins two corners whose index differs in one bit
_EDGES = np.array([(i, i ^ bit) for i in range(8) for bit in (4, 2, 1) if not i & bit])


@dataclass(frozen=True, eq=False)
class OrientedBox:
    """
    Box with its own orthonormal axes, in global coordinates.

    Attributes:
        center: Box center, shape (3,)
        axes: Unit axes as rows, shape (3, 3)
        half: Half-extents along `axes`, shape (3,)
    """

    center: FloatArray
    axes: FloatArray
    half: FloatArray

    @classmethod
    def from_local_extent(cls, origin: npt.ArrayLike, axis_x: npt.ArrayLike, axis_y: npt.ArrayLike, local_min: npt.ArrayLike, local_max: npt.ArrayLike) -> OrientedBox:
        """
        Build a box from an extent read in a local coordinate system.

        Args:
            origin: Local system origin in global coordinates
            axis_x: Local X axis, any length
            axis_y: Local Y axis, any length, made orthogonal to `axis_x`
            local_min: Extent minimum in local coordinates
            local_max: Extent maximum in local coordinates

        Returns:
            The box in global coordinates
        """
        x = _unit(np.asarray(axis_x, dtype=float))
        y_raw = np.asarray(axis_y, dtype=float)
        y = _unit(y_raw - x * (y_raw @ x))
        axes = np.array([x, y, np.cross(x, y)])
        lo, hi = np.asarray(local_min, dtype=float), np.asarray(local_max, dtype=float)
        return cls(center=np.asarray(origin, dtype=float) + (lo + hi) / 2 @ axes, axes=axes, half=(hi - lo) / 2)

    def aligned_with(self, axis_x: npt.ArrayLike, axis_y: npt.ArrayLike, tolerance: float = EPSILON) -> bool:
        """
        Check whether every box axis is parallel to one axis of another coordinate system.

        Then the box projected into that system is exactly as tight as the solid inside it.

        Args:
            axis_x: X axis of the other system, any length
            axis_y: Y axis of the other system, any length
            tolerance: Allowed sine of the angle between parallel axes

        Returns:
            True if the box is aligned with the system
        """
        x = np.asarray(axis_x, dtype=float)
        y = np.asarray(axis_y, dtype=float)
        x, y = x / np.linalg.norm(x), y / np.linalg.norm(y)
        other = np.array([x, y, np.cross(x, y)])
        # Each box axis must line up with one of the other axes, in either direction
        cosines = np.clip(np.max(np.abs(self.axes @ other.T), axis=1), 0.0, 1.0)
        return bool(np.all(np.sqrt(1.0 - cosines**2) <= tolerance))

    def corners(self) -> FloatArray:
        """
        Return the 8 corner points.

        Returns:
            Corners, shape (8, 3), row index bits are (x, y, z) sign
        """
        return self.center + (_CORNER_SIGNS * self.half) @ self.axes

    def project(self, axis: FloatArray) -> tuple[float, float]:
        """
        Project the box on a unit axis.

        Args:
            axis: Unit direction

        Returns:
            (min, max) of the projection
        """
        c = float(self.center @ axis)
        r = float(self.half @ np.abs(self.axes @ axis))
        return c - r, c + r

    def distance_to_points(self, points: FloatArray) -> FloatArray:
        """
        Return the distance from each point to the box, 0 inside.

        Args:
            points: Points in global coordinates, shape (n, 3)

        Returns:
            Distances in mm, shape (n,)
        """
        local = (points - self.center) @ self.axes.T
        return np.linalg.norm(np.maximum(np.abs(local) - self.half, 0.0), axis=-1)


def _unit(v: FloatArray) -> FloatArray:
    """
    Scale a vector to length 1.

    Args:
        v: FloatArray to normalize

    Returns:
        Unit vector

    Raises:
        ValueError: If the vector has zero length.
    """
    length = np.linalg.norm(v)
    if length < EPSILON:
        raise ValueError("Cannot normalize a zero-length vector")
    return v / length


def segment_distances(p1: FloatArray, q1: FloatArray, p2: FloatArray, q2: FloatArray) -> FloatArray:
    """
    Return the shortest distances between segments, for any broadcastable shapes (..., 3).

    numpy has no segment-to-segment distance, so this is the closest-point method from
    Ericson, Real-Time Collision Detection, section 5.1.9, done for all pairs at once.

    Args:
        p1: Starts of the first segments
        q1: Ends of the first segments
        p2: Starts of the second segments
        q2: Ends of the second segments

    Returns:
        Distances in mm, the broadcast shape without the last axis
    """
    d1, d2, r = q1 - p1, q2 - p2, p1 - p2
    a, b, c = np.sum(d1 * d1, -1), np.sum(d1 * d2, -1), np.sum(d1 * r, -1)
    e, f = np.sum(d2 * d2, -1), np.sum(d2 * r, -1)
    denom = a * e - b * b
    # EPSILON only tells zero from non-zero here. A wrong branch on a near-zero squared length
    # still gives a point on the segment, and the result is clamped
    with np.errstate(divide="ignore", invalid="ignore"):
        # Parallel or point segments take s = 0, any value on the segment is as good
        s = np.where(denom > EPSILON, np.clip((b * f - c * e) / denom, 0.0, 1.0), 0.0)
        t = np.where(e > EPSILON, (b * s + f) / e, 0.0)
        # When t leaves the second segment, clamp it and recompute s
        s = np.where(t < 0.0, np.where(a > EPSILON, np.clip(-c / a, 0.0, 1.0), 0.0), s)
        s = np.where(t > 1.0, np.where(a > EPSILON, np.clip((b - c) / a, 0.0, 1.0), 0.0), s)
        # A point as the second segment fixes t = 0
        s = np.where((e <= EPSILON) & (a > EPSILON), np.clip(-c / a, 0.0, 1.0), s)
    t = np.clip(t, 0.0, 1.0)
    return np.linalg.norm(p1 + d1 * s[..., None] - p2 - d2 * t[..., None], axis=-1)


def _penetration_depth(a: OrientedBox, b: OrientedBox) -> float | None:
    """
    Run the separating-axis test on two boxes.

    The depth is the shortest move along any tested axis that gets the boxes clear of
    each other. For partly overlapping boxes it equals the overlap length. For a box
    inside another it includes the way out, e.g. an embed 290 mm deep in a wall gives
    about 300, not its own 10 mm thickness.

    Args:
        a: First box
        b: Second box

    Returns:
        Shortest move to get clear in mm, or None when the boxes are separated
    """
    crosses = np.cross(a.axes[:, None, :], b.axes[None, :, :]).reshape(9, 3)
    lengths = np.linalg.norm(crosses, axis=1)
    # Near-parallel edges give no new separating direction
    axes = np.vstack([a.axes, b.axes, crosses[lengths > EPSILON] / lengths[lengths > EPSILON, None]])
    a_center, b_center = axes @ a.center, axes @ b.center
    a_radius, b_radius = np.abs(axes @ a.axes.T) @ a.half, np.abs(axes @ b.axes.T) @ b.half
    # Move b past a's far side, or past a's near side, whichever is shorter
    depth = np.minimum(a_center + a_radius - (b_center - b_radius), b_center + b_radius - (a_center - a_radius))
    return None if np.any(depth < 0.0) else float(depth.min())


def _separated_distance(a: OrientedBox, b: OrientedBox) -> float:
    """
    Return the exact distance between two disjoint boxes.

    The closest points of two disjoint convex boxes are a corner and a box, or two edges.

    Args:
        a: First box
        b: Second box

    Returns:
        Distance in mm
    """
    a_corners, b_corners = a.corners(), b.corners()
    corner = min(b.distance_to_points(a_corners).min(), a.distance_to_points(b_corners).min())
    a_edges, b_edges = a_corners[_EDGES], b_corners[_EDGES]
    edge = segment_distances(a_edges[:, None, 0], a_edges[:, None, 1], b_edges[None, :, 0], b_edges[None, :, 1]).min()
    return float(min(corner, edge))


def box_gap(a: OrientedBox, b: OrientedBox) -> tuple[float, float]:
    """
    Return the clear distance and the penetration between two boxes.

    Args:
        a: First box
        b: Second box

    Returns:
        (gap, penetration). One of them is always 0.
    """
    depth = _penetration_depth(a, b)
    if depth is not None:
        return 0.0, depth
    return _separated_distance(a, b), 0.0


def relation(gap: float, penetration: float, tolerance: float) -> Relation:
    """
    Classify contact between two boxes.

    Args:
        gap: Clear distance in mm
        penetration: Penetration depth in mm
        tolerance: Contact tolerance in mm, applied to both gap and penetration

    Returns:
        'boxes_overlap', 'touching' or 'near'
    """
    if penetration > tolerance:
        return "boxes_overlap"
    if gap <= tolerance:
        return "touching"
    return "near"


def aabb(boxes: Sequence[OrientedBox], grow: float = 0.0) -> Extent:
    """
    Return the global axis-aligned extent of one or more boxes.

    Args:
        boxes: At least one box
        grow: Distance in mm added on every side

    Returns:
        (min corner, max corner)
    """
    corners = np.vstack([box.corners() for box in boxes])
    return corners.min(axis=0) - grow, corners.max(axis=0) + grow


def smaller_box(*boxes: OrientedBox) -> OrientedBox:
    """
    Return the box with the smallest volume.

    Callers pass boxes that all enclose the same part, so the smallest one is the
    tightest fit and keeps every gap as close to the real one as boxes allow.

    Args:
        boxes: At least one box

    Returns:
        The smallest box, the first one on a tie
    """
    return min(boxes, key=lambda box: float(np.prod(box.half)))


def search_extents(box: OrientedBox, grow: float, max_pieces: int = 16) -> list[Extent]:
    """
    Cover a box grown by `grow` with axis-aligned extents for a spatial search.

    The extent of a rotated long box is much larger than the box, e.g. a 10 m beam at
    45 degrees in plan spans about 7 x 7 m. Such a box is cut along its length into pieces
    whose extents stay close to it. A box whose extent is at most twice its own volume
    keeps a single extent.

    Args:
        box: Box to cover
        grow: Distance in mm added on every side
        max_pieces: Most pieces one box is cut into

    Returns:
        Extents whose union covers everything within `grow` of the box
    """
    lo, hi = aabb([box], grow)
    if np.prod(hi - lo) <= 2 * np.prod(2 * (box.half + grow)):
        return [(lo, hi)]
    i = int(np.argmax(box.half))
    length = 2 * box.half[i]
    # Pieces about as long as the box is wide, so each piece's extent stays tight
    piece = max(float(np.sort(2 * box.half)[1]), 2 * grow, 1.0)
    count = min(max_pieces, max(1, math.ceil(length / piece)))
    half = box.half.copy()
    half[i] = length / count / 2
    offsets = -box.half[i] + (np.arange(count) + 0.5) * (length / count)
    return [aabb([OrientedBox(center=box.center + box.axes[i] * offset, axes=box.axes, half=half)], grow) for offset in offsets]


# Offsets along a box's long axis, as fractions of its half-length, where containment is sampled
BOX_SAMPLE_OFFSETS = np.array([-0.8, -0.4, 0.0, 0.4, 0.8])
# Fractions along each polyline leg where containment is sampled. Ends are left out so a bar end flush with a face does not count
LEG_SAMPLE_FRACTIONS = np.array([0.1, 0.3, 0.5, 0.7, 0.9])


def box_sample_points(box: OrientedBox) -> FloatArray:
    """
    Return points along the long axis of a box, for containment tests.

    One point at the box center misses an object that is only partly inside
    a host, so points are spread over its length.

    Args:
        box: Box of the object

    Returns:
        Points, shape (5, 3)
    """
    i = int(np.argmax(box.half))
    return box.center + np.outer(BOX_SAMPLE_OFFSETS * box.half[i], box.axes[i])


def polyline_sample_points(points: npt.ArrayLike) -> FloatArray:
    """
    Return points along every leg of a polyline, for containment tests.

    Args:
        points: Polyline vertices, shape (n, 3)

    Returns:
        Points, shape (5 * (n - 1), 3), or the single vertex for a one-point polyline
    """
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    if len(pts) < 2:
        return pts.copy()
    starts, legs = pts[:-1], pts[1:] - pts[:-1]
    return (starts[:, None, :] + legs[:, None, :] * LEG_SAMPLE_FRACTIONS[None, :, None]).reshape(-1, 3)


def aabb_gap(a: Extent, b: Extent) -> float:
    """
    Return the distance between two axis-aligned extents, 0 when they overlap.

    Args:
        a: (min corner, max corner)
        b: (min corner, max corner)

    Returns:
        Distance in mm
    """
    return float(np.linalg.norm(np.maximum.reduce([b[0] - a[1], a[0] - b[1], np.zeros(3)])))


def _interval(boxes: Sequence[OrientedBox], axis: FloatArray) -> tuple[float, float]:
    """
    Project several boxes on one axis.

    Args:
        boxes: At least one box
        axis: Unit direction

    Returns:
        (min, max) over all boxes
    """
    projections = [box.project(axis) for box in boxes]
    return min(p[0] for p in projections), max(p[1] for p in projections)


def sides(source: Sequence[OrientedBox], neighbour: Sequence[OrientedBox], tolerance: float) -> list[str]:
    """
    List the global sides of the source on which the neighbour lies entirely.

    Args:
        source: Boxes of the source
        neighbour: Boxes of the neighbour
        tolerance: Contact tolerance in mm

    Returns:
        Side names in `SIDE_ORDER`
    """
    (s_min, s_max), (n_min, n_max) = aabb(source), aabb(neighbour)
    found = set()
    for k, (positive, negative) in enumerate(SIDE_NAMES):
        if n_min[k] >= s_max[k] - tolerance:
            found.add(positive)
        if n_max[k] <= s_min[k] + tolerance:
            found.add(negative)
    return [name for name in SIDE_ORDER if name in found]


def ranked_axes(box: OrientedBox) -> tuple[FloatArray, FloatArray]:
    """
    Order box axes by extent as length, width and thickness.

    Equal extents keep coordinate-system order.

    Args:
        box: Oriented box

    Returns:
        (axes as rows, full extents), both ordered length, width, thickness
    """
    order = np.argsort(-box.half, kind="stable")
    return box.axes[order], 2 * box.half[order]


def axis_overlap(axes_box: OrientedBox, source: Sequence[OrientedBox], neighbour: Sequence[OrientedBox]) -> dict[str, float]:
    """
    Measure how far source and neighbour overlap along the source's own axes.

    Args:
        axes_box: Box whose length, width and thickness axes are used
        source: Boxes of the source
        neighbour: Boxes of the neighbour

    Returns:
        Overlap in mm per axis name, 0 when separated
    """
    axes, _ = ranked_axes(axes_box)
    result = {}
    for name, axis in zip(AXIS_NAMES, axes, strict=True):
        s_min, s_max = _interval(source, axis)
        n_min, n_max = _interval(neighbour, axis)
        result[name] = max(min(s_max, n_max) - max(s_min, n_min), 0.0)
    return result


def angle_label(angle: float, angle_tolerance: float) -> str:
    """
    Label an angle between 0 and 90 degrees.

    Args:
        angle: Angle in degrees
        angle_tolerance: Tolerance in degrees

    Returns:
        'parallel', 'perpendicular' or 'skew'
    """
    if angle <= angle_tolerance:
        return "parallel"
    if angle >= 90.0 - angle_tolerance:
        return "perpendicular"
    return "skew"


def orientation(a: OrientedBox, b: OrientedBox, tolerance: float, angle_tolerance: float) -> dict[str, dict[str, float | str] | None]:
    """
    Compare the length axes and the thickness axes of two boxes.

    An axis is undefined when its extent is within `tolerance` of the next one, e.g. the
    thickness of a square column. The label is decided before the angle is rounded.

    Args:
        a: First box
        b: Second box
        tolerance: Extent tie tolerance in mm
        angle_tolerance: Label tolerance in degrees

    Returns:
        Per axis name ('length', 'thickness'), the angle rounded to 0.1 and its label, or None when either axis is undefined
    """
    (a_axes, a_ext), (b_axes, b_ext) = ranked_axes(a), ranked_axes(b)
    result: dict[str, dict[str, float | str] | None] = {}
    # Length is defined when it beats the width, thickness when the width beats it
    for name, index, (longer, shorter) in (("length", 0, (0, 1)), ("thickness", 2, (1, 2))):
        if a_ext[longer] - a_ext[shorter] <= tolerance or b_ext[longer] - b_ext[shorter] <= tolerance:
            result[name] = None
            continue
        # Axes have no direction, so the absolute cosine folds the angle into 0..90
        angle = float(np.degrees(np.arccos(min(abs(float(a_axes[index] @ b_axes[index])), 1.0))))
        result[name] = {"angle_deg": round(angle, 1), "label": angle_label(angle, angle_tolerance)}
    return result


# Edits of existing elements

Point3D = tuple[float, float, float]


def shifted_ends(start: Point3D, end: Point3D, start_offset: Point3D | None, end_offset: Point3D | None, min_length: float = 1.0) -> tuple[Point3D, Point3D]:
    """
    Displace the ends of a linear element and check that it keeps a length.

    Args:
        start: Current start point
        end: Current end point
        start_offset: Displacement of the start point, None to keep it
        end_offset: Displacement of the end point, None to keep it
        min_length: Shortest length in mm the element may be left with

    Returns:
        The new start and end point

    Raises:
        ValueError: If the new length is below `min_length` or the element would turn by 90 degrees or more
    """
    new_start = start if start_offset is None else (start[0] + start_offset[0], start[1] + start_offset[1], start[2] + start_offset[2])
    new_end = end if end_offset is None else (end[0] + end_offset[0], end[1] + end_offset[1], end[2] + end_offset[2])
    length = math.dist(new_start, new_end)
    if length < min_length:
        raise ValueError(f"The element would be left with a length of {length:.1f} mm, at least {min_length:g} mm is required")
    # A displacement of the wrong sign or size turns the element around, which is a mistake and not an edit
    if sum((n - o) * (b - a) for n, o, a, b in zip(new_end, new_start, start, end)) <= 0:
        raise ValueError("The element would turn by 90 degrees or more, check the sign and the size of the displacement")
    return new_start, new_end


def _segments_cross(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray) -> bool:
    """Tell whether the 2D segments ab and cd cross or touch."""

    def side(p: np.ndarray, q: np.ndarray, r: np.ndarray) -> float:
        return float((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]))

    def within(p: np.ndarray, q: np.ndarray, r: np.ndarray) -> bool:
        # r is on the line pq, so it only has to lie inside the box of p and q
        return bool(min(p[0], q[0]) - EPSILON <= r[0] <= max(p[0], q[0]) + EPSILON and min(p[1], q[1]) - EPSILON <= r[1] <= max(p[1], q[1]) + EPSILON)

    d1, d2, d3, d4 = side(c, d, a), side(c, d, b), side(a, b, c), side(a, b, d)
    if d1 * d2 < 0 and d3 * d4 < 0:
        return True
    return any(abs(dist) < EPSILON and within(p, q, r) for dist, p, q, r in ((d1, c, d, a), (d2, c, d, b), (d3, a, b, c), (d4, a, b, d)))


def _segments_properly_cross(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray) -> bool:
    """Tell whether the 2D segments ab and cd cross at a point inside both, touching does not count."""

    def side(p: np.ndarray, q: np.ndarray, r: np.ndarray) -> float:
        return float((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]))

    return side(c, d, a) * side(c, d, b) < 0 and side(a, b, c) * side(a, b, d) < 0


def _segments_overlap(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray) -> bool:
    """Tell whether the 2D segments ab and cd lie on one line and share a stretch longer than a point."""
    ab = b - a
    length = float(np.hypot(ab[0], ab[1]))
    if length < EPSILON:
        return False
    # Distance of c and d from the line ab, then where they fall along it
    if any(abs(float(ab[0] * (p[1] - a[1]) - ab[1] * (p[0] - a[0]))) / length >= EPSILON for p in (c, d)):
        return False
    t_c, t_d = float((c - a) @ ab) / length, float((d - a) @ ab) / length
    return min(length, max(t_c, t_d)) - max(0.0, min(t_c, t_d)) > EPSILON


def edited_contour(
    points: Sequence[Point3D],
    moves: Sequence[tuple[int, Point3D]],
    removes: Sequence[int],
    inserts: Sequence[tuple[int, Point3D]],
    min_edge: float = 1.0,
    flatness: float = 1.0,
) -> list[tuple[int | None, Point3D]]:
    """
    Apply move, remove and insert edits to a contour by current index.

    All indices refer to the points as they are now.

    Each kept point is displaced by its move, a removed point is dropped and an insert is placed
    right after the point it names, even when that point is removed. A point the edits leave in
    place keeps its source index, so the caller can keep what else belongs to it, such as a chamfer.

    Only what the edit changes is checked, so a plate that is already slightly off can still be edited.
    Edges that already touched at a point before the edit may keep touching, but not cross or overlap.
    A changed point must stay within `flatness` of the plane of the current contour, as a plate is flat
    and Tekla would otherwise tilt it and move the other points too.

    Args:
        points: Current contour points
        moves: Pairs of the point index and its displacement
        removes: Indices of the points to drop
        inserts: Pairs of the index to insert after and the absolute point
        min_edge: Shortest edge in mm a changed point may be left with
        flatness: Largest distance in mm a changed point may lie off the plane of the current contour

    Returns:
        Pairs of the source index (None for an inserted point) and the new point

    Raises:
        ValueError: If an index is out of range or repeated, fewer than 3 points remain, or the contour
            would have a short edge, a point off the plane, a zero area or edges that cross
    """
    count = len(points)
    move_indices = [i for i, _ in moves]
    named = [*move_indices, *removes, *(after for after, _ in inserts)]
    bad = sorted({i for i in named if not 0 <= i < count})
    if bad:
        raise ValueError(f"Point index {bad} is out of range, the contour has {count} points (0 to {count - 1})")
    if len(set(removes)) != len(removes):
        raise ValueError("A point is listed to remove more than once")
    if len(set(move_indices)) != len(move_indices):
        raise ValueError("A point is listed to move more than once")
    if set(move_indices) & set(removes):
        raise ValueError("A point cannot be moved and removed in the same call")

    shifts = dict(moves)
    edited: list[tuple[int | None, Point3D]] = []
    for i, point in enumerate(points):
        if i not in removes:
            shift = shifts.get(i, (0.0, 0.0, 0.0))
            edited.append((i, (point[0] + shift[0], point[1] + shift[1], point[2] + shift[2])))
        edited.extend((None, new) for after, new in inserts if after == i)

    if len(edited) < 3:
        raise ValueError(f"The contour would be left with {len(edited)} points, at least 3 are required")

    # A point is changed when it is new or moved by a non-zero displacement
    changed = [source is None or any(shifts.get(source, (0.0, 0.0, 0.0))) for source, _ in edited]
    ring = edited + edited[:1]
    for k in range(len(edited)):
        if (changed[k] or changed[(k + 1) % len(edited)]) and math.dist(ring[k][1], ring[k + 1][1]) < min_edge:
            raise ValueError(f"The contour would have an edge shorter than {min_edge:g} mm")
    # Two changed points that meet without being neighbours also leave a spike of zero width
    for a, b in itertools.combinations(range(len(edited)), 2):
        if (changed[a] or changed[b]) and math.dist(edited[a][1], edited[b][1]) < min_edge:
            raise ValueError(f"Two contour points would end up less than {min_edge:g} mm apart")

    # Plane of the current contour, the normal is the direction of least spread
    current = np.array(points, dtype=float)
    origin = current.mean(axis=0)
    _, _, axes = np.linalg.svd(current - origin)
    for (source, point), is_changed in zip(edited, changed):
        off_plane = abs(float((np.array(point) - origin) @ axes[2]))
        if is_changed and off_plane > flatness:
            raise ValueError(f"A contour point would lie {off_plane:.1f} mm off the plane of the plate (limit {flatness:g} mm), a plate is flat, so keep the point on that plane")

    # Crossing edges and zero area, judged on the plane of the current contour
    flat = np.array([[(np.array(p) - origin) @ axes[0], (np.array(p) - origin) @ axes[1]] for _, p in edited])
    n = len(flat)

    def touching_pairs(ring: np.ndarray) -> set[frozenset[int]]:
        # Pairs of edges, named by the index of their first point, that cross or touch in the current contour
        m = len(ring)
        return {
            frozenset((a, b)) for a, b in itertools.combinations(range(m), 2) if not (b == a + 1 or (a == 0 and b == m - 1)) and _segments_cross(ring[a], ring[(a + 1) % m], ring[b], ring[(b + 1) % m])
        }

    before = touching_pairs(np.array([[(np.array(p) - origin) @ axes[0], (np.array(p) - origin) @ axes[1]] for p in points]))

    def edge_id(k: int) -> int | None:
        # The current edge an edited edge still is, None for an edge the edit creates (an insert or the gap of a removed point)
        start, end = edited[k][0], edited[(k + 1) % n][0]
        return start if start is not None and end == (start + 1) % count else None

    for a, b in itertools.combinations(range(n), 2):
        # Neighbouring edges share a point, so only the others can cross
        if b == a + 1 or (a == 0 and b == n - 1):
            continue
        if _segments_cross(flat[a], flat[(a + 1) % n], flat[b], flat[(b + 1) % n]):
            ids = (edge_id(a), edge_id(b))
            # A point contact the plate already had stays allowed, unless the edit turned it into a real crossing or an overlap
            edge_a, edge_b = (flat[a], flat[(a + 1) % n]), (flat[b], flat[(b + 1) % n])
            if None not in ids and frozenset(ids) in before and not _segments_properly_cross(*edge_a, *edge_b) and not _segments_overlap(*edge_a, *edge_b):
                continue
            raise ValueError("The contour would cross itself")
    area = 0.5 * abs(float(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(flat, np.roll(flat, -1, axis=0)))))
    if area < min_edge * min_edge:
        raise ValueError("The contour would have no area")
    return edited
