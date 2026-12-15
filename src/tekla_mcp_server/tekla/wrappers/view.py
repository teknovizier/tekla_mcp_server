"""
Module for Tekla Drawing View wrappers.
"""

from typing import Any, overload

from tekla_mcp_server.geometry import BBox, points_reach_box
from tekla_mcp_server.tekla.loader import SystemType, SystemArray, DrawingView, DrawingObject, SectionMark, SectionMarkBase, BindingFlags, MatrixFactory, Point
from tekla_mcp_server.init import logger


class TeklaDrawingView:
    """
    A thin wrapper around a Tekla Structures drawing View object.
    """

    def __init__(self, view: DrawingView):
        """
        Wrap a Tekla drawing view.

        Args:
            view: Tekla `DrawingView` object
        """
        self._view = view
        self._view_key: str | None = None

    @property
    def view(self) -> DrawingView:
        """Returns the underlying DrawingView instance."""
        return self._view

    @property
    def name(self) -> str | None:
        """Returns the view name, or None if blank."""
        raw = (getattr(self._view, "Name", "") or "").strip()
        return raw or None

    @property
    def label(self) -> str:
        """
        Returns the view's label text, assembled from TagsAttributes.TagA1 through TagA5.

        Some view types expose no `TagsAttributes` at all - returns an empty string in that case.
        """
        # Lazy import: drawing_utils imports TeklaDrawingView (via tekla.wrappers), so a
        # top-level import here would be circular
        from tekla_mcp_server.tekla.drawing_utils import render_content_elements

        try:
            tags = self._view.Attributes.TagsAttributes
        except AttributeError:
            return ""
        parts: list[str] = []
        for i in range(1, 6):
            member = getattr(tags, f"TagA{i}", None)
            if member is None:
                continue
            content = getattr(member, "TagContent", None)
            if content is None:
                continue
            try:
                rendered = render_content_elements(content).strip()
            except Exception as e:
                logger.debug("Failed to iterate TagA%d content for view '%s': %s", i, self.view_key, e)
                continue
            if rendered:
                parts.append(rendered)
        return " | ".join(parts)

    @property
    def view_type(self) -> str:
        """Returns the semantic view type (e.g. 'SectionView', 'FrontView')."""
        try:
            return str(self._view.ViewType)
        except Exception:
            return self._view.GetType().Name

    @property
    def view_key(self) -> str:
        """
        Key: {ViewType}_{Identifier.ID}.

        Unlike Tekla ModelObject types, DrawingView does NOT have a public
        GUID or Identifier property - they are deliberately non-public in the
        Tekla.Structures.Drawing namespace. This uses the same reflection
        workaround as the drawing revision mark.

        The Identifier.ID is NOT stable across Tekla sessions - IDs are reassigned
        when the model is reopened, so the key may change between server runs.

        Falls back to {ViewType}_{origin_x}_{origin_y} if the ID cannot be
        read via reflection. Cached on first access so the key remains stable
        for the lifetime of this wrapper (e.g. does not change after a move).
        """
        if self._view_key is not None:
            return self._view_key
        try:
            pi = self._view.GetType().GetProperty(
                "Identifier",
                BindingFlags.Instance | BindingFlags.NonPublic,
            )
            if pi is not None:
                self._view_key = f"{self.view_type}_{pi.GetValue(self._view, None).ID}"
                return self._view_key
        except Exception:
            pass
        self._view_key = f"{self.view_type}_{round(self._view.Origin.X)}_{round(self._view.Origin.Y)}"
        return self._view_key

    @property
    def scale(self) -> float:
        """Returns the view scale."""
        return self._view.Attributes.Scale

    @property
    def display_settings(self) -> dict[str, Any]:
        """Returns the current display attribute values for this view."""
        attrs = self._view.Attributes
        return {
            "scale": attrs.Scale,
            "show_part_openings_or_recess_symbol": attrs.ShowPartOpeningsOrRecessSymbol,
            "reflected_view": attrs.ReflectedView,
            "undeformed_view": attrs.UndeformedView,
            "unfolded_view": attrs.UnfoldedView,
        }

    @property
    def is_sheet(self) -> bool:
        """Returns whether this is the sheet view."""
        return self._view.IsSheet

    @property
    def origin_x(self) -> float:
        """Returns the X origin of the view on the sheet (mm)."""
        return round(self._view.Origin.X, 1)

    @property
    def origin_y(self) -> float:
        """Returns the Y origin of the view on the sheet (mm)."""
        return round(self._view.Origin.Y, 1)

    @property
    def width(self) -> float:
        """Returns the view width (mm)."""
        return round(self._view.Width, 1)

    @property
    def height(self) -> float:
        """Returns the view height (mm)."""
        return round(self._view.Height, 1)

    @property
    def origin(self) -> tuple[float, float]:
        """Returns the (x, y) origin of the view on the sheet (mm)."""
        return (round(self._view.Origin.X, 1), round(self._view.Origin.Y, 1))

    @origin.setter
    def origin(self, xy: tuple[float, float]) -> None:
        """
        Sets the view origin (x, y) in mm.

        Raises:
            ValueError: If `xy` is not an (x, y) tuple.
        """
        if not isinstance(xy, tuple) or len(xy) != 2:
            raise ValueError(f"Expected (x, y) tuple, got {xy!r}")
        self._view.Origin = Point(xy[0], xy[1], 0)

    @property
    def frame_origin(self) -> tuple[float, float]:
        """
        Bottom-left corner (x, y) of the visible view frame on the sheet (mm).

        Unlike `origin` (the view's coordinate-system origin, which for
        section and detail views sits at the cut line or detail callout
        inside the source view), this is the corner of the visible view box:
        the view occupies the rectangle `frame_origin` + (`width`, `height`)
        on the sheet.
        """
        aabb = self._view.GetAxisAlignedBoundingBox()
        return (round(aabb.MinPoint.X, 1), round(aabb.MinPoint.Y, 1))

    def modify(self) -> bool:
        """
        Commits attribute changes to Tekla.

        Returns:
            True on success
        """
        return self._view.Modify()

    def delete(self) -> bool:
        """
        Deletes the view from the drawing.

        Returns:
            True on success
        """
        return self._view.Delete()

    def set_attributes(
        self,
        scale: float | None = None,
        show_part_openings_or_recess_symbol: bool | None = None,
        reflected_view: bool | None = None,
        undeformed_view: bool | None = None,
        unfolded_view: bool | None = None,
    ) -> bool:
        """
        Sets one or more display attributes and commits via Modify().

        Only attributes passed as non-None are changed.

        Args:
            scale: New scale value (e.g. 20 for 1:20, 50 for 1:50).
            show_part_openings_or_recess_symbol: Show opening/recess symbols for parts.
            reflected_view: Show the view reflected (mirrored).
            undeformed_view: Show parts in their undeformed (unbent) state.
            unfolded_view: Show parts unfolded (flattened).

        Returns:
            True if Modify() succeeded.
        """
        attrs = self._view.Attributes
        if scale is not None:
            attrs.Scale = scale
        if show_part_openings_or_recess_symbol is not None:
            attrs.ShowPartOpeningsOrRecessSymbol = show_part_openings_or_recess_symbol
        if reflected_view is not None:
            attrs.ReflectedView = reflected_view
        if undeformed_view is not None:
            attrs.UndeformedView = undeformed_view
        if unfolded_view is not None:
            attrs.UnfoldedView = unfolded_view
        self._view.Attributes = attrs
        return self._view.Modify()

    @overload
    def get_all_objects(self) -> list[DrawingObject] | None: ...

    @overload
    def get_all_objects(self, type_filter: list[type]) -> list[DrawingObject] | None: ...

    def get_all_objects(self, type_filter: list[type] | None = None) -> list[DrawingObject] | None:
        """
        Return all DrawingObject instances in this view as a plain list.

        Pass a list of types to let Tekla pre-filter via `GetAllObjects(Type[])`.

        Args:
            type_filter: Types to include

        Returns:
            Drawing objects, or None if enumeration fails (e.g. disconnection or corrupted view state)

        Raises:
            ValueError: If `type_filter` is an empty list.
        """
        if type_filter is not None and not type_filter:
            raise ValueError("type_filter must not be empty")
        try:
            if type_filter is None:
                enum = self._view.GetAllObjects()
            else:
                enum = self._view.GetAllObjects(SystemArray[SystemType](type_filter))
            result: list[Any] = []
            while enum.MoveNext():
                obj = enum.Current
                if obj is not None:
                    result.append(obj)
            return result
        except Exception as e:
            logger.warning("get_all_objects() failed for view '%s': %s", self.view_key, e)
            return None

    def get_shortening(self) -> tuple[list[tuple[float, float, float, float]], float]:
        """
        Return the view's visible-area boxes and the shortening seam offset.

        A view with part shortening renders only the regions inside its
        visible-area restriction boxes (view-local model mm). Two or more
        boxes mean the space between them is cut out of the rendered view,
        with `offset` sheet mm drawn between the halves at each cut.

        Returns:
            Tuple of (boxes, offset). Each box is (xmin, ymin, xmax, ymax).
            Returns ([], 0.0) if the query fails.
        """
        try:
            boxes = [(b.MinPoint.X, b.MinPoint.Y, b.MaxPoint.X, b.MaxPoint.Y) for b in self._view.GetVisibleAreaRestrictionBoxes()]
            offset = float(self._view.Attributes.Shortening.Offset)
            return boxes, offset
        except Exception as e:
            logger.warning("get_shortening() failed for view '%s': %s", self.view_key, e)
            return [], 0.0

    def get_section_marks(self) -> list[tuple[str, SectionMark]]:
        """
        Return all SectionMark objects in this view as (mark_name, mark) tuples.

        A SectionMark labels a cut taken in this view. Its MarkName matches
        the name of the section view it produced.

        Returns:
            List of (mark_name, mark) tuples. Empty if none found or
            enumeration fails. Marks with a blank MarkName are skipped.
        """
        objs = self.get_all_objects([SectionMark])
        if objs is None:
            return []
        result: list[tuple[str, SectionMark]] = []
        for obj in objs:
            attrs = obj.Attributes
            if attrs is None:
                continue
            name = attrs.MarkName or ""
            if name:
                result.append((name, obj))
        return result

    @property
    def frame_box(self) -> BBox:
        """
        Visible view frame on the sheet (mm), unrounded.
        """
        aabb = self._view.GetAxisAlignedBoundingBox()
        return BBox(aabb.MinPoint.X, aabb.MinPoint.Y, aabb.MaxPoint.X, aabb.MaxPoint.Y)

    def to_view_coords(self, point: Point) -> tuple[float, float]:
        """
        Convert a global model point to this view's 2D coordinates.

        These are the coordinates of the objects placed in the view, such as section
        mark points, in model mm and not scaled to the sheet.

        Args:
            point: Point in global model coordinates

        Returns:
            (x, y) in the view's coordinate system
        """
        local = MatrixFactory.ToCoordinateSystem(self._view.ViewCoordinateSystem).Transform(point)
        return (local.X, local.Y)

    def from_view_coords(self, x: float, y: float) -> Point:
        """
        Convert a point in this view's 2D coordinates to a global model point.

        Args:
            x: X in the view's coordinate system (model mm)
            y: Y in the view's coordinate system (model mm)

        Returns:
            The point in global model coordinates
        """
        return MatrixFactory.FromCoordinateSystem(self._view.ViewCoordinateSystem).Transform(Point(x, y, 0))

    def to_sheet(self, x: float, y: float) -> tuple[float, float]:
        """
        Return where a point in this view's coordinates lands on the sheet, unrounded.

        Args:
            x: X in the view's coordinate system (model mm)
            y: Y in the view's coordinate system (model mm)

        Returns:
            (x, y) on the sheet in mm
        """
        origin, scale = self._view.Origin, self.scale
        return (origin.X + x / scale, origin.Y + y / scale)

    def shift(self, dx: float, dy: float) -> bool:
        """
        Move the view on the sheet by an offset and apply it with `Modify()`.

        Only the offset is added to the exact origin, so an axis with a zero offset
        stays where it is. If `Modify()` fails, the old origin is put back.

        Args:
            dx: Offset in X (mm)
            dy: Offset in Y (mm)

        Returns:
            Whether `Modify()` succeeded

        Raises:
            Exception: Whatever `Modify()` raises, after the old origin is put back
        """
        old = self._view.Origin
        self._view.Origin = Point(old.X + dx, old.Y + dy, old.Z)
        try:
            ok = bool(self.modify())
        except Exception:
            self._view.Origin = Point(old.X, old.Y, old.Z)
            raise
        if not ok:
            self._view.Origin = Point(old.X, old.Y, old.Z)
        return ok

    @property
    def restriction_box(self) -> BBox:
        """
        Part of the model the view shows, in its own coordinates (model mm), without depth.
        """
        box = self._view.RestrictionBox
        return BBox(box.MinPoint.X, box.MinPoint.Y, box.MaxPoint.X, box.MaxPoint.Y)

    def shows(self, points: list[Point]) -> bool:
        """
        Check whether the box around global model points reaches into the view's restriction box.

        Args:
            points: Points in global model coordinates

        Returns:
            True if some of that box lies inside the view's depth and extent
        """
        to_view = MatrixFactory.ToCoordinateSystem(self._view.ViewCoordinateSystem)
        local = [to_view.Transform(p) for p in points]
        box = self._view.RestrictionBox
        lo, hi = box.MinPoint, box.MaxPoint
        return points_reach_box([(p.X, p.Y, p.Z) for p in local], (lo.X, lo.Y, lo.Z), (hi.X, hi.Y, hi.Z))

    def create_section(
        self, left: tuple[float, float], right: tuple[float, float], depth_up: float, depth_down: float, view_settings: str, mark_settings: str
    ) -> tuple["TeklaDrawingView", SectionMark]:
        """
        Cut a section view from this view.

        Tekla places the new view at this view's origin, the caller moves it.
        Settings names are not checked here: Tekla loads blank defaults for an unknown name.

        Args:
            left: Left point of the section mark in this view's coordinates
            right: Right point of the section mark in this view's coordinates
            depth_up: Depth on the side the section looks to (mm)
            depth_down: Depth on the other side (mm)
            view_settings: Saved section view settings name ('.vi' file)
            mark_settings: Saved section mark settings name ('.cs' file)

        Returns:
            (section_view, section_mark)

        Raises:
            RuntimeError: If Tekla refuses to create the section
        """
        ok, section_view, section_mark = DrawingView.CreateSectionView(
            self._view,
            Point(left[0], left[1], 0),
            Point(right[0], right[1], 0),
            Point(self._view.Origin),
            depth_up,
            depth_down,
            DrawingView.ViewAttributes(view_settings),
            SectionMarkBase.SectionMarkAttributes(mark_settings),
            None,
            None,
        )
        if not ok or section_view is None:
            raise RuntimeError(f"Tekla could not create the section view in view '{self.view_key}'")
        return TeklaDrawingView(section_view), section_mark

    def to_dict(self, sheet_number: int | None = None) -> dict[str, Any]:
        """
        Returns a serialisable dict of all view metadata.

        Args:
            sheet_number: 1-based sheet number this view belongs to, for
                drawings combining multiple sheets into one sheet view.
                Assigned to the page with which the view's visible frame
                (`frame_origin` + `width`/`height`) has the largest overlap.
                Ignored for the sheet view itself.

        Returns:
            View metadata
        """
        if self.is_sheet:
            # Sheet view has no label, scale or frame_origin - those are
            # per-model-view concepts. Omit them to avoid confusion
            return {
                "name": self.name,
                "view_key": self.view_key,
                "view_type": self.view_type,
                "is_sheet": True,
                "origin_x": self.origin_x,
                "origin_y": self.origin_y,
                "width": self.width,
                "height": self.height,
            }
        fx, fy = self.frame_origin
        return {
            "name": self.name,
            "label": self.label,
            "view_key": self.view_key,
            "view_type": self.view_type,
            "is_sheet": False,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "frame_origin_x": fx,
            "frame_origin_y": fy,
            "width": self.width,
            "height": self.height,
            "sheet_number": sheet_number,
            "display_settings": self.display_settings,
        }
