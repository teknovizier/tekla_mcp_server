"""
Module for Tekla ModelObject wrappers.
"""

from __future__ import annotations

import math
from collections.abc import Generator, Iterable
from dataclasses import asdict, dataclass
from pathlib import PureWindowsPath
from typing import Any, Literal, overload

import numpy as np

from tekla_mcp_server.config import get_config, get_tolerance
from tekla_mcp_server.geometry import FloatArray, polyline_sample_points
from tekla_mcp_server.init import logger
from tekla_mcp_server.models import AssemblySnapshot, NumberingSeries, PartSnapshot, ReinforcementSnapshot, BeamType, OffsetInput, PointInput, PositionInput
from tekla_mcp_server.uda import Uda
from tekla_mcp_server.utils import find_bolt_catalog_error, validate_property_type
from tekla_mcp_server.tekla.interop import to_array_list

from tekla_mcp_server.tekla.loader import (
    Assembly,
    Beam,
    BaseWeld,
    BoltGroup,
    BooleanPart,
    ContourPlate,
    ContourPoint,
    Part,
    ModelObject,
    Offset,
    Point,
    LineSegment,
    Position,
    Reinforcement,
    Solid,
    Hashtable,
    Phase,
    ReferenceModel,
    ReferenceModelObject,
)


from tekla_mcp_server.tekla.snapshot_builder import SnapshotBuilder
from tekla_mcp_server.tekla.template_attrs_parser import TemplateAttributeParser

ZERO_GUID = "00000000-0000-0000-0000-000000000000"


def get_tekla_classes(material_key: str) -> set[int]:
    """
    Get all tekla_classes for a material group from the config.

    Args:
        material_key: Material group key

    Returns:
        Tekla class numbers
    """
    material = get_config().element_types.get(material_key, {})
    return {tekla_class for type_config in material.values() for tekla_class in type_config.get("tekla_classes", [])}


# Class IDs identifying embedded-detail subassemblies
EMBEDDED_DETAILS_CLASSES: set[int] = get_tekla_classes("MATERIAL_EMBEDDED")
# Class IDs identifying reinforcement objects
REINFORCEMENT_CLASSES: set[int] = get_tekla_classes("MATERIAL_REINFORCEMENT")


POSITION_PLANE_MAP = {
    "LEFT": Position.PlaneEnum.LEFT,
    "MIDDLE": Position.PlaneEnum.MIDDLE,
    "RIGHT": Position.PlaneEnum.RIGHT,
}
POSITION_DEPTH_MAP = {
    "FRONT": Position.DepthEnum.FRONT,
    "MIDDLE": Position.DepthEnum.MIDDLE,
    "BEHIND": Position.DepthEnum.BEHIND,
}
POSITION_ROTATION_MAP = {
    "FRONT": Position.RotationEnum.FRONT,
    "TOP": Position.RotationEnum.TOP,
    "BACK": Position.RotationEnum.BACK,
    "BELOW": Position.RotationEnum.BELOW,
}


class BoundingBox:
    """
    Bounding box calculated from Tekla report properties, or from a solid via `from_solid`.

    Extracts BOUNDING_BOX_MIN/MAX_X/Y/Z report properties from a Tekla model object
    and provides geometric analysis methods.

    Attributes:
        min_x: Minimum X coordinate
        max_x: Maximum X coordinate
        min_y: Minimum Y coordinate
        max_y: Maximum Y coordinate
        min_z: Minimum Z coordinate
        max_z: Maximum Z coordinate
    """

    _PROPERTY_NAMES = ("BOUNDING_BOX_MIN_X", "BOUNDING_BOX_MAX_X", "BOUNDING_BOX_MIN_Y", "BOUNDING_BOX_MAX_Y", "BOUNDING_BOX_MIN_Z", "BOUNDING_BOX_MAX_Z")
    _PROPERTY_LIST = to_array_list(_PROPERTY_NAMES)

    def __init__(self, model_object: TeklaModelObject):
        """
        Read all six coordinates in one batched call, about 3x faster than six single reads.

        Args:
            model_object: Wrapped object to measure

        Raises:
            ValueError: If any coordinate is unavailable for this object.
        """
        # Returns (ok, values). A property Tekla cannot read is left out of the table
        _, values = model_object.model_object.GetDoubleReportProperties(BoundingBox._PROPERTY_LIST, Hashtable())
        missing = [name for name in BoundingBox._PROPERTY_NAMES if not values.ContainsKey(name)]
        if missing:
            raise ValueError(f"Bounding box unavailable, missing {missing}")
        self.min_x, self.max_x, self.min_y, self.max_y, self.min_z, self.max_z = (float(values[name]) for name in BoundingBox._PROPERTY_NAMES)

    @classmethod
    def from_solid(cls, solid: Solid | None) -> BoundingBox | None:
        """
        Build a box from a solid's axis-aligned extent, without report properties.

        Args:
            solid: Tekla solid, or None

        Returns:
            The solid's bounding box, or None when there is no solid
        """
        if not solid:
            return None
        box = cls.__new__(cls)
        mn, mx = solid.MinimumPoint, solid.MaximumPoint
        box.min_x, box.max_x, box.min_y, box.max_y, box.min_z, box.max_z = mn.X, mx.X, mn.Y, mx.Y, mn.Z, mx.Z
        return box

    @property
    def centroid(self) -> tuple[float, float, float]:
        """
        Center point of bounding box.
        """
        return (
            (self.min_x + self.max_x) / 2,
            (self.min_y + self.max_y) / 2,
            (self.min_z + self.max_z) / 2,
        )

    @property
    def diagonal(self) -> float:
        """
        Diagonal length of bounding box.
        """
        return math.sqrt((self.max_x - self.min_x) ** 2 + (self.max_y - self.min_y) ** 2 + (self.max_z - self.min_z) ** 2)

    @staticmethod
    def matching_tolerances() -> tuple[float, float]:
        """
        Read the configured matching tolerances, the single place their defaults live.

        Returns:
            (overlap tolerance in mm, centroid tolerance factor of the diagonal)
        """
        return get_tolerance("default", 20.0), get_tolerance("center_tolerance_factor", default=0.05)

    def overlaps(self, other: BoundingBox, tol: float | None = None) -> bool:
        """
        Check if bounding boxes overlap within tolerance.

        Args:
            other: Box to compare with
            tol: Overlap tolerance in mm

        Returns:
            True if the boxes overlap
        """
        if tol is None:
            tol = BoundingBox.matching_tolerances()[0]
        return (
            self.min_x <= other.max_x + tol
            and self.max_x >= other.min_x - tol
            and self.min_y <= other.max_y + tol
            and self.max_y >= other.min_y - tol
            and self.min_z <= other.max_z + tol
            and self.max_z >= other.min_z - tol
        )

    def matches(self, other: BoundingBox, tol: float | None = None, center_tol_factor: float | None = None) -> bool:
        """
        Match using spatial overlap + centroid distance.

        Args:
            other: Box to compare with
            tol: Overlap tolerance in mm
            center_tol_factor: Centroid tolerance as diagonal fraction

        Returns:
            True if the boxes match
        """
        if tol is None or center_tol_factor is None:
            default_tol, default_factor = BoundingBox.matching_tolerances()
            tol = default_tol if tol is None else tol
            center_tol_factor = default_factor if center_tol_factor is None else center_tol_factor
        if not self.overlaps(other, tol):
            return False

        c1, c2 = self.centroid, other.centroid
        dist = math.sqrt((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2)

        diag = max(self.diagonal, other.diagonal)
        adaptive_tol = max(center_tol_factor * diag, tol)

        return dist <= adaptive_tol


def _point_inside(solid: Solid, x: float, y: float, z: float) -> bool:
    """
    Odd/even ray-cast test - returns True if the point lies inside `solid`.

    Casts a ray in a non-axis-aligned direction to avoid grazing hits, counts
    only forward-half-space intersections. An odd count means inside.
    Does not handle invalid solids. Callers must validate before calling.

    Args:
        solid: Container solid
        x: Point X
        y: Point Y
        z: Point Z

    Returns:
        True if the point is inside `solid`
    """
    # Ray direction: irrational-ratio, non-axis-aligned values avoid accidental
    # alignment with flat faces or edges (which would cause a grazing/tangent hit
    # counted as 0 or 2 intersections instead of 1, corrupting the parity).
    # Magnitudes are ~1 km in Tekla's mm units - large enough to exit any realistic
    # structural element from any origin inside it, small enough to stay within
    # floating-point precision for the Tekla geometry kernel.
    dx, dy, dz = 1.2345e6, 0.9182e6, 0.4571e6
    hits = solid.Intersect(LineSegment(Point(x, y, z), Point(x + dx, y + dy, z + dz)))
    if hits is None:
        return False
    count = sum(1 for i in range(hits.Count) if (hits[i].X - x) * dx + (hits[i].Y - y) * dy + (hits[i].Z - z) * dz > 0)
    return count % 2 == 1


def _points_inside(solid: Solid, points: FloatArray) -> FloatArray:
    """
    Return the points that lie inside a solid.

    Points outside the solid's bounding box are dropped without a ray.

    Args:
        solid: Valid container solid
        points: Points, shape (n, 3)

    Returns:
        Inside points, shape (m, 3)
    """
    mn, mx = solid.MinimumPoint, solid.MaximumPoint
    candidates = points[np.all((points >= (mn.X, mn.Y, mn.Z)) & (points <= (mx.X, mx.Y, mx.Z)), axis=1)]
    mask = np.array([_point_inside(solid, float(x), float(y), float(z)) for x, y, z in candidates], dtype=bool)
    return candidates[mask] if len(candidates) else candidates


class SolidGeometryMixin:
    """Mixin for wrapped model objects that support Tekla solid geometry queries."""

    @property
    def model_object(self) -> ModelObject:
        """
        Return the wrapped model object, provided by the host class.

        Raises:
            NotImplementedError: If the host class does not override it.
        """
        raise NotImplementedError

    def get_solid(self) -> Solid:
        """
        Returns the solid of the model object.

        Returns:
            The object's solid
        """
        return self.model_object.GetSolid()

    def _cached_solid(self, raw: bool, solids: dict[str, Any]) -> Solid:
        """
        Return the NORMAL or RAW solid of this object, built once per `solids` dict.

        Args:
            raw: RAW solid (without cuts) instead of NORMAL. Only parts have one
            solids: Solid cache for this object

        Returns:
            The solid, possibly None or invalid
        """
        key = "raw" if raw else "normal"
        if key not in solids:
            # Some Tekla types don't support SolidCreationTypeEnum, so fall back to GetSolid()
            if isinstance(self, TeklaPart):
                solids[key] = self.get_solid(Solid.SolidCreationTypeEnum.RAW if raw else Solid.SolidCreationTypeEnum.NORMAL)
            else:
                solids[key] = self.get_solid()
        return solids[key]

    def _normal_within_raw(self, solids: dict[str, Any]) -> bool:
        """
        Return True if the NORMAL solid of this part lies within its RAW solid.

        Cuts only remove material, but a boolean add puts material outside the RAW solid
        and a fitting can lengthen a part past it. Built once per `solids` dict.

        Args:
            solids: Solid cache for this object

        Returns:
            True if every point of the NORMAL solid is also in the RAW solid
        """
        if "normal_within_raw" not in solids:
            normal, raw = self._cached_solid(False, solids), self._cached_solid(True, solids)
            within = bool(normal and raw and normal.IsValid() and raw.IsValid())
            if within:
                nmn, nmx, rmn, rmx = normal.MinimumPoint, normal.MaximumPoint, raw.MinimumPoint, raw.MaximumPoint
                tol = 1.0
                within = all(r0 - tol <= n0 and n1 <= r1 + tol for n0, n1, r0, r1 in ((nmn.X, nmx.X, rmn.X, rmx.X), (nmn.Y, nmx.Y, rmn.Y, rmx.Y), (nmn.Z, nmx.Z, rmn.Z, rmx.Z)))
            if within:
                booleans = self.model_object.GetBooleans()
                while within and booleans.MoveNext():
                    boolean = booleans.Current
                    within = not (isinstance(boolean, BooleanPart) and boolean.Type == BooleanPart.BooleanTypeEnum.BOOLEAN_ADD)
            solids["normal_within_raw"] = within
        return solids["normal_within_raw"]

    def contains_any_point(self, points: FloatArray, raw: bool = False, solids: dict[str, Any] | None = None, on_error: bool = True) -> bool:
        """
        Return True if any of the points lies inside this object's solid.

        Each point gets an odd/even ray-cast test, see `_point_inside`. Points outside
        the solid's bounding box are skipped without a ray. For a NORMAL test of a part,
        points are first tested against the RAW solid when the NORMAL solid lies within it:
        a ray against the few RAW faces is far cheaper than against a NORMAL solid cut by
        hundreds of embeds, and a point outside RAW cannot be inside NORMAL.

        Pass the same `solids` dict for repeated tests against this object to build each
        solid only once. The model must not change meanwhile.

        An invalid solid or a geometry failure returns `on_error`. The safe answer depends on
        the caller: True when "inside" reports a problem, False when "inside" clears one.

        Args:
            points: Points in the current work plane, shape (n, 3)
            raw: Test against the RAW solid (without cuts) of a part. Embeds cut their own
                holes and recesses into the concrete, so only the RAW solid still contains them
            solids: Solid cache for this object
            on_error: Answer when the solid cannot be tested

        Returns:
            True if a point is inside, False for no points
        """
        if len(points) == 0:
            return False
        if solids is None:
            solids = {}
        try:
            solid = self._cached_solid(raw, solids)
            if not solid or not solid.IsValid():
                logger.warning("contains_any_point: solid invalid (%s), answering %s", "None" if not solid else "!IsValid()", on_error)
                return on_error

            if not raw and isinstance(self, TeklaPart) and self._normal_within_raw(solids):
                points = _points_inside(self._cached_solid(True, solids), points)
            mn, mx = solid.MinimumPoint, solid.MaximumPoint
            inside_box = np.all((points >= (mn.X, mn.Y, mn.Z)) & (points <= (mx.X, mx.Y, mx.Z)), axis=1)
            return any(_point_inside(solid, float(x), float(y), float(z)) for x, y, z in points[inside_box])
        except Exception:
            logger.warning("contains_any_point containment test failed, answering %s", on_error)
            return on_error


def wrap_model_object(model_object: ModelObject) -> TeklaModelObject | None:
    """
    Wraps a Tekla ModelObject in the appropriate wrapper class.

    Args:
        model_object: Tekla object to wrap

    Returns:
        - TeklaAssembly if the object is an Assembly
        - TeklaBoltGroup if the object is a BoltGroup
        - TeklaBeam if the object is a Beam
        - TeklaContourPlate if the object is a ContourPlate
        - TeklaPart if the object is a Part
        - TeklaReferenceModel if the object is a ReferenceModel
        - TeklaReferenceModelObject if the object is a ReferenceModelObject
        - TeklaReinforcement if the object is a TeklaReinforcement
        - TeklaBooleanPart if the object is a BooleanPart
        - TeklaWeld if the object is a weld
        - None for any other object types (e.g. components, grids), which callers report as skipped
    """
    if isinstance(model_object, Assembly):
        return TeklaAssembly(model_object)
    elif isinstance(model_object, BoltGroup):
        return TeklaBoltGroup(model_object)
    elif isinstance(model_object, BooleanPart):
        return TeklaBooleanPart(model_object)
    elif isinstance(model_object, Beam):
        return TeklaBeam(model_object)
    elif isinstance(model_object, ContourPlate):
        return TeklaContourPlate(model_object)
    elif isinstance(model_object, Part):
        return TeklaPart(model_object)
    elif isinstance(model_object, ReferenceModel):
        return TeklaReferenceModel(model_object)
    elif isinstance(model_object, ReferenceModelObject):
        return TeklaReferenceModelObject(model_object)
    elif isinstance(model_object, Reinforcement):
        return TeklaReinforcement(model_object)
    elif isinstance(model_object, BaseWeld):
        return TeklaWeld(model_object)
    else:
        return None


def wrap_model_objects(model_objects: Iterable) -> Generator[TeklaModelObject, None, None]:
    """
    Wraps each Tekla ModelObject in the appropriate wrapper class.

    Currently only some of the objects are supported, the other object types will be ignored.

    Args:
        model_objects: Tekla objects to wrap

    Yields:
        TeklaModelObject: The wrapper for each supported object.
    """
    for model_object in model_objects:
        wrapped = wrap_model_object(model_object)
        if wrapped is not None:
            yield wrapped


def _get_top_assembly(assembly: ModelObject) -> "TeklaAssembly":
    """
    Walks up the object tree and returns the topmost Assembly wrapper.

    Args:
        assembly: Starting assembly

    Returns:
        Wrapped top-level assembly
    """
    parent = assembly.GetAssembly()
    while parent is not None:
        assembly = parent
        parent = assembly.GetAssembly()
    return TeklaAssembly(assembly)


class TeklaModelObject:
    """
    A base wrapper class around the Tekla Structures ModelObject object.
    """

    def __init__(self, model_object: ModelObject):
        """
        Wrap a Tekla model object.

        Args:
            model_object: Tekla object to wrap
        """
        self._model_object = model_object

    @property
    def model_object(self) -> ModelObject:
        """
        Returns the underlying ModelObject instance.
        """
        return self._model_object

    @property
    def id(self) -> int:
        """
        Returns the ID of the Tekla model object.
        """
        return self.model_object.Identifier.ID

    @property
    def guid(self) -> str:
        """
        Returns the GUID of the Tekla model object.
        """
        return self.model_object.Identifier.GUID.ToString()

    @property
    def element_type(self) -> str:
        """
        Returns the Tekla C# class name of the model object (e.g. 'Beam', 'ContourPlate', 'Assembly').
        """
        return type(self._model_object).__name__

    @property
    def phase(self) -> int:
        """
        Returns the phase number of the Tekla model object.

        Raises:
            AttributeError: If Tekla cannot return the phase.
        """
        is_ok, phase = self.model_object.GetPhase()
        if not is_ok:
            raise AttributeError("Failed to retrieve phase.")

        return phase.PhaseNumber

    @property
    def cog(self) -> Point:
        """
        Retrieves the center of gravity (COG) point for a given Tekla model object.
        """
        cog_x = self.get_report_property("COG_X")
        cog_y = self.get_report_property("COG_Y")
        cog_z = self.get_report_property("COG_Z")

        return Point(cog_x, cog_y, cog_z)

    @property
    def bounding_box(self) -> BoundingBox | None:
        """
        Get bounding box from report properties.
        """
        try:
            return BoundingBox(self)
        except Exception:
            return None

    def modify(self) -> bool:
        """
        Commits pending property changes to the model.

        Returns:
            True if modified
        """
        return self.model_object.Modify()

    def _write_and_modify(self, values: dict[str, Any]) -> str | None:
        """
        Set attributes on the object and save them, restoring them if the save fails.

        A value `Modify()` rejects would otherwise stay on the in-memory object, and every
        later `Modify()` would send it again, saving it or failing the later writes too.

        Args:
            values: Tekla attribute names and the values to write. A dotted name such as
                'Profile.ProfileString' sets an attribute of a nested object

        Returns:
            None on success, otherwise the reason the write failed
        """
        previous: list[tuple[Any, str, Any]] = []
        try:
            for path, value in values.items():
                *owners, attr = path.split(".")
                target = self.model_object
                for owner in owners:
                    target = getattr(target, owner)
                previous.append((target, attr, getattr(target, attr)))
                setattr(target, attr, value)
            if self.modify():
                return None
            reason = "Modify() failed"
        except Exception as e:
            reason = str(e)
        for target, attr, value in reversed(previous):
            try:
                setattr(target, attr, value)
            except Exception as e:
                logger.warning("Could not restore %s on %s after a failed write: %s", attr, self.guid, str(e))
        return reason

    def _set_phase(self, phase: int) -> str | None:
        """
        Set the phase and save it, restoring the previous phase if the save fails.

        Args:
            phase: Phase number

        Returns:
            None on success, otherwise the reason the write failed
        """
        has_previous, previous = self.model_object.GetPhase()
        if not self.model_object.SetPhase(Phase(phase)):
            return "SetPhase returned False"
        if self.modify():
            return None
        if has_previous:
            self.model_object.SetPhase(previous)
        return "Modify() failed"

    def delete(self) -> bool:
        """
        Deletes the object from the model.

        Returns:
            True if deleted
        """
        return self.model_object.Delete()

    def get_top_level_assembly(self) -> "TeklaAssembly | None":
        """
        Gets top level assembly.

        Returns:
            Top-level assembly, or None
        """
        try:
            assembly = self._model_object.GetAssembly()
        except Exception:
            return None
        if assembly is None:
            return None
        return _get_top_assembly(assembly)

    def get_report_property(self, property_name: str) -> str | int | float:
        """
        Retrieves a report property for a given Tekla model object.
        Uses TemplateAttributeParser to determine the data type.

        Args:
            property_name: Report property name

        Returns:
            Property value

        Raises:
            KeyError: If the property is not found in Tekla's attribute definitions.
            AttributeError: If the property retrieval fails for the given element.
        """
        report_property = TemplateAttributeParser.get_attribute(property_name)
        is_ok, value = self.model_object.GetReportProperty(property_name, report_property.data_type())
        if not is_ok:
            raise AttributeError(f"Failed to retrieve property `{property_name}`.")

        return value

    def get_user_property(self, property_name: str, property_type: type) -> str | int | float:
        """
        Retrieves a user property for a given Tekla model object.

        Args:
            property_name: UDA name
            property_type: Expected value type

        Returns:
            Property value

        Raises:
            TypeError: If the provided property type is not str, int, or float.
            AttributeError: If the property retrieval fails for the given element.
        """
        validate_property_type(property_type)
        is_ok, value = self.model_object.GetUserProperty(property_name, property_type())
        if not is_ok:
            raise AttributeError(f"Failed to retrieve property `{property_name}`.")

        return value

    def set_user_property(self, property_name: str, property_value: str | int | float, *, verify: bool = True) -> bool:
        """
        Sets a user property for a given Tekla model object.

        Tekla returns True even when it stores something else, so with `verify` the name and
        text are checked, the stored value is read back and a mismatch is undone.

        Args:
            property_name: UDA name
            property_value: Value to set
            verify: Check the value before and after writing it

        Returns:
            True if set

        Raises:
            TypeError: If the provided property type is not str, int, or float.
            ValueError: If `verify` finds the value cannot be stored as given.
        """
        validate_property_type(type(property_value))
        if not verify:
            return self.model_object.SetUserProperty(property_name, property_value)
        return Uda(self.model_object.GetUserProperty, self.model_object.SetUserProperty).write(property_name, property_value)

    def get_all_user_properties(self) -> dict[str, str | int | float]:
        """
        Gets all user properties for a given Tekla model object.

        Returns:
            UDA names mapped to values
        """
        hash_table = Hashtable()
        self.model_object.GetAllUserProperties(hash_table)
        return {key: hash_table[key] for key in hash_table.Keys}

    def get_multiple_report_properties(self, prop_names: list[str]) -> dict[str, str | int | float | None]:
        """
        Fetches multiple report properties.

        Args:
            prop_names: Report property names

        Returns:
            Names mapped to values, None if unavailable
        """
        result: dict[str, str | int | float | None] = {}
        for prop in prop_names:
            try:
                result[prop] = self.get_report_property(prop)
            except Exception:
                result[prop] = None
        return result

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets element properties as dict.
        Override in subclasses to add type-specific properties.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Element properties
        """
        return {
            "guid": self.guid,
            "phase": self.phase,
            "user_properties": self.get_all_user_properties(),
            "report_properties": self._get_report_properties(resolved_report_props),
        }

    def _get_report_properties(self, resolved_report_props: list[str] | None = None) -> list[dict[str, Any]]:
        """
        Internal method to extract report properties.

        Expects names already resolved by `TemplateAttributeParser.resolve_attributes`,
        callers resolve once per tool call instead of once per element.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Report property entries with name, type, unit and value
        """
        if not resolved_report_props:
            return []

        result = []
        for attr_name in resolved_report_props:
            value = None
            parsed_prop = None
            try:
                parsed_prop = TemplateAttributeParser.get_attribute(attr_name)
                value = self.get_report_property(attr_name)
            except KeyError:
                # Resolved names are always cached, so this means the caller passed a raw name
                logger.warning("Attribute '%s' not found in cache - pass names resolved by `resolve_attributes`", attr_name)
            except Exception:
                logger.debug("Property '%s' not available for this element", attr_name)

            if parsed_prop is not None:
                result.append(
                    {
                        "name": parsed_prop.name,
                        "data_type": parsed_prop.data_type.__name__,
                        "unit": parsed_prop.unit,
                        "value": value,
                    }
                )
        return result

    def _set_property(self, prop_name: str, value: str) -> None:
        """
        Set a property on the model object and save it, restoring it if the save fails.

        Args:
            prop_name: Name of the property. Supports dotted paths up to two levels
                deep (e.g. 'Profile.ProfileString'). Deeper paths raise ValueError.
            value: Value to set

        Raises:
            ValueError: If the property path is too deep.
            RuntimeError: If Tekla does not save the value.
        """
        if prop_name.count(".") > 1:
            raise ValueError(f"Property path too deep: '{prop_name}'")
        reason = self._write_and_modify({prop_name: value})
        if reason is not None:
            raise RuntimeError(reason)


class TeklaReferenceModelObject(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures ReferenceModelObject object.
    """

    def get_report_property(self, property_name: str) -> str | int | float:
        """
        Retrieves a report property from ReferenceModelObject.

        First tries using TemplateAttributeParser via base class method.
        Falls back to using str type if not found in attribute definitions.
        Falls back to trying with "EXTERNAL." prefix for IFC properties.

        Args:
            property_name: Name of the report property to retrieve

        Returns:
            Property value as str, int, or float

        Raises:
            AttributeError: If the property retrieval fails
        """
        try:
            return super().get_report_property(property_name)
        except KeyError:
            is_ok, value = self.model_object.GetReportProperty(property_name, str())
            if not is_ok:
                is_ok, value = self.model_object.GetReportProperty(f"EXTERNAL.{property_name}", str())
                if not is_ok:
                    raise AttributeError(f"Failed to retrieve property `{property_name}`.")

        return value

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets element properties as dict for IFC reference objects.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Element properties
        """
        props = super().get_properties(resolved_report_props)
        props["guid"] = self.get_report_property("GUID")
        return props


@dataclass
class TeklaReferenceModelRevision:
    """
    One revision of a reference model.
    """

    id: int
    time: str
    file_name: str
    is_current: bool


class TeklaReferenceModel(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures ReferenceModel object.
    """

    @property
    def title(self) -> str:
        """
        Returns the reference model title.
        """
        return self.model_object.Title

    @property
    def file_path(self) -> str:
        """
        Returns the full path of the reference model file.
        For local use only.
        """
        return self.model_object.Filename

    @property
    def file_name(self) -> str:
        """
        Returns the reference model file name without the directory.
        """
        return PureWindowsPath(self.model_object.Filename).name

    @property
    def revisions(self) -> list[TeklaReferenceModelRevision]:
        """
        Returns all revisions of the reference model, oldest first.
        """
        revisions = [
            TeklaReferenceModelRevision(
                id=revision.Id,
                time=revision.Time.ToString("s"),
                file_name=PureWindowsPath(revision.FileName).name,
                is_current=revision.IsCurrentRevision,
            )
            for revision in self.model_object.GetRevisions()
        ]
        return sorted(revisions, key=lambda revision: revision.time)


class TeklaBooleanPart(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures BooleanPart object.

    Selection and GUID lookup return a cut part as its BooleanPart, which shares the
    ID and GUID of the operative part. Moving or copying it carries the cut along.
    """

    @property
    def operative_part(self) -> TeklaModelObject | None:
        """
        The part that defines the shape of the cut.
        """
        return wrap_model_object(self.model_object.OperativePart)

    @property
    def father(self) -> TeklaModelObject | None:
        """
        The part the cut is applied to.
        """
        raw = self.model_object.Father
        if raw is None:
            return None
        return wrap_model_object(raw)

    def get_top_level_assembly(self) -> TeklaAssembly | None:
        """
        Returns the top-level assembly of the cut part's father part.

        Returns:
            Top-level assembly, or None
        """
        father = self.father
        return father.get_top_level_assembly() if father is not None else None


@dataclass
class PartReference:
    """
    A part referenced by GUID, with its name and position for display.
    """

    guid: str | None
    name: str | None
    position: str | None


@dataclass
class BoltedParts:
    """
    The two parts a bolt connects.
    """

    part_to_be_bolted: PartReference
    part_to_bolt_to: PartReference


class TeklaBoltGroup(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures BoltGroup object.
    """

    @property
    def bolt_standard(self) -> str:
        """
        Returns the bolt standard (catalog identifier).
        """
        return self.model_object.BoltStandard

    @property
    def bolt_size(self) -> float:
        """
        Returns the bolt size (diameter, mm).
        """
        return self.model_object.BoltSize

    @property
    def bolt_type(self) -> str:
        """
        Returns where the bolts are fitted: 'site' or 'workshop'.
        """
        return "workshop" if self.model_object.BoltType == BoltGroup.BoltTypeEnum.BOLT_TYPE_WORKSHOP else "site"

    @property
    def has_bolt(self) -> bool:
        """
        Returns False when the group makes only holes, with no bolt.
        """
        return bool(self.model_object.Bolt)

    @property
    def bolt_length(self) -> float | None:
        """
        Returns the bolt length in mm as calculated by Tekla, or None if unavailable.

        The length is calculated from the connected parts plus the extra length,
        so it is read only. A group with no bolt reports the hole depth.
        """
        try:
            return float(self.get_report_property("LENGTH"))
        except (AttributeError, KeyError):
            return None

    @property
    def cut_length(self) -> float:
        """
        Returns the cut length in mm.
        """
        return self.model_object.CutLength

    @property
    def extra_length(self) -> float:
        """
        Returns the extra length in mm added to the calculated bolt length.
        """
        return self.model_object.ExtraLength

    @property
    def tolerance(self) -> float:
        """
        Returns the hole tolerance in mm.
        """
        return self.model_object.Tolerance

    @property
    def bolt_count(self) -> int:
        """
        Returns the number of bolts in the group.
        """
        return self.model_object.BoltPositions.Count

    @property
    def connected_parts(self) -> BoltedParts:
        """
        Returns the GUID, name and position of the two parts this bolt connects.
        """

        def _connected_part(part: Part | None) -> PartReference:
            """
            Build a `PartReference` from a connected part, if it is one.

            Args:
                part: Connected part, or None

            Returns:
                Part reference, empty if not a part
            """
            if not isinstance(part, Part):
                return PartReference(guid=None, name=None, position=None)
            wrapped = wrap_model_object(part)
            if not isinstance(wrapped, TeklaPart):
                return PartReference(guid=None, name=None, position=None)
            return PartReference(guid=wrapped.guid, name=wrapped.name, position=wrapped.position)

        return BoltedParts(
            part_to_be_bolted=_connected_part(self.model_object.PartToBeBolted),
            part_to_bolt_to=_connected_part(self.model_object.PartToBoltTo),
        )

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets bolt group properties as dict.

        The writable `bolt_*` keys match the arguments of `set_properties`, so a value
        read here can be written back unchanged.

        Args:
            resolved_report_props: Extra report property names, already resolved

        Returns:
            dict with the base properties, the bolt properties and the connected parts
        """
        props = super().get_properties(resolved_report_props)
        props.update(
            {
                "bolt_standard": self.bolt_standard,
                "bolt_size": self.bolt_size,
                "bolt_type": self.bolt_type,
                "bolt_cut_length": self.cut_length,
                "bolt_extra_length": self.extra_length,
                "bolt_tolerance": self.tolerance,
                "bolt_length": self.bolt_length,
                "bolt_count": self.bolt_count,
                "has_bolt": self.has_bolt,
                "connected_parts": asdict(self.connected_parts),
            }
        )
        return props

    def set_properties(
        self,
        bolt_standard: str | None = None,
        bolt_size: float | None = None,
        bolt_cut_length: float | None = None,
        bolt_extra_length: float | None = None,
        bolt_tolerance: float | None = None,
        bolt_type: Literal["site", "workshop"] | None = None,
        phase: int | None = None,
        user_properties: dict[str, Any] | None = None,
        bolt_catalog: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """
        Sets properties on the bolt group.

        Args:
            bolt_standard: Bolt standard (catalog identifier)
            bolt_size: Bolt diameter in mm
            bolt_cut_length: Length that defines how far the bolt cuts through parts, in mm
            bolt_extra_length: Extra length added to the calculated bolt length, in mm
            bolt_tolerance: Hole tolerance in mm
            bolt_type: Where the bolts are fitted, 'site' or 'workshop'
            phase: Phase number
            user_properties: UDA names and values
            bolt_catalog: Bolt catalog items to validate the standard and size against.
                Validation is skipped when None or empty.

        Returns:
            Summary of changes made per property, plus a list of per-property errors
        """
        changes: dict[str, int] = {
            "bolt_standard": 0,
            "bolt_size": 0,
            "bolt_cut_length": 0,
            "bolt_extra_length": 0,
            "bolt_tolerance": 0,
            "bolt_type": 0,
            "phase": 0,
            "udas": 0,
        }
        errors: list[dict[str, str]] = []

        if bolt_type is not None:
            bolt_type_enum = {"site": BoltGroup.BoltTypeEnum.BOLT_TYPE_SITE, "workshop": BoltGroup.BoltTypeEnum.BOLT_TYPE_WORKSHOP}.get(bolt_type)
            if bolt_type_enum is None:
                errors.append({"property": "bolt_type", "reason": f"Must be 'site' or 'workshop', got '{bolt_type}'"})
            else:
                reason = self._write_and_modify({"BoltType": bolt_type_enum})
                if reason is None:
                    changes["bolt_type"] = 1
                else:
                    errors.append({"property": "bolt_type", "reason": reason})

        # Standard and size form one catalog entry, so they are validated and written together
        if bolt_standard is not None or bolt_size is not None:
            keys = [key for key, value in (("bolt_standard", bolt_standard), ("bolt_size", bolt_size)) if value is not None]
            standard = bolt_standard if bolt_standard is not None else self.bolt_standard
            size = bolt_size if bolt_size is not None else self.bolt_size
            # Tekla accepts any size on `Modify()`, so a size is checked even when no catalog is available
            if bolt_size is not None and not (math.isfinite(bolt_size) and bolt_size > 0):
                reason = f"Must be a finite number > 0, got {bolt_size}"
            else:
                reason = find_bolt_catalog_error(standard, size, bolt_catalog) if bolt_catalog else None
            if reason is None:
                reason = self._write_and_modify({"BoltStandard": standard, "BoltSize": float(size)})
            if reason is None:
                for key in keys:
                    changes[key] = 1
            else:
                errors.extend({"property": key, "reason": reason} for key in keys)

        for key, attr, value, minimum in (
            ("bolt_cut_length", "CutLength", bolt_cut_length, 0.0),
            ("bolt_extra_length", "ExtraLength", bolt_extra_length, 0.0),
            ("bolt_tolerance", "Tolerance", bolt_tolerance, 0.0),
        ):
            if value is None:
                continue
            if not math.isfinite(value) or value < minimum:
                errors.append({"property": key, "reason": f"Must be a finite number >= {minimum}, got {value}"})
                continue
            reason = self._write_and_modify({attr: float(value)})
            if reason is None:
                changes[key] = 1
            else:
                errors.append({"property": key, "reason": reason})

        if phase is not None:
            try:
                reason = self._set_phase(phase)
            except Exception as e:
                reason = str(e)
            if reason is None:
                changes["phase"] = 1
            else:
                errors.append({"property": "phase", "reason": reason})

        if user_properties:
            for key, value in user_properties.items():
                try:
                    if self.set_user_property(key, value):
                        changes["udas"] += 1
                    else:
                        errors.append({"property": f"uda:{key}", "reason": "SetUserProperty returned False"})
                except Exception as e:
                    errors.append({"property": f"uda:{key}", "reason": str(e)})

        return {**changes, "errors": errors}


def _weld_type_name(weld_type: Any) -> str:
    """
    Turn a `WeldTypeEnum` value into a readable name, e.g. 'WELD_TYPE_FILLET' into 'fillet'.

    Args:
        weld_type: `BaseWeld.WeldTypeEnum` value

    Returns:
        Lowercase type name without the 'WELD_TYPE_' prefix
    """
    return str(weld_type).removeprefix("WELD_TYPE_").lower()


def resolve_weld_type(type_name: str) -> Any:
    """
    Resolve a weld type name to the Tekla weld type enum member.

    Args:
        type_name: Name as `get_properties` returns it, e.g. 'fillet' or 'none'

    Returns:
        The `BaseWeld.WeldTypeEnum` member, or None if the name is unknown
    """
    # Two enum members lack the 'WELD_TYPE_' prefix, and a None check is needed because the 'none' member may be falsy
    weld_type = getattr(BaseWeld.WeldTypeEnum, f"WELD_TYPE_{type_name.upper()}", None)
    if weld_type is None:
        weld_type = getattr(BaseWeld.WeldTypeEnum, type_name.upper(), None)
    return weld_type


def weld_attribute_writes(
    weld_type_above: str | None = None,
    weld_type_below: str | None = None,
    weld_prefix_above: str | None = None,
    weld_prefix_below: str | None = None,
    weld_size_above: float | None = None,
    weld_size_below: float | None = None,
    weld_length_above: float | None = None,
    weld_length_below: float | None = None,
    weld_edge_around: str | None = None,
    weld_workshop_site: str | None = None,
) -> list[tuple[str, str, Any, str | None]]:
    """
    Translate the `weld_*` settings into the attributes to write on a Tekla weld.

    Only the settings that are given are returned. Used both to write them on an
    inserted weld and on a weld that is not inserted yet.

    Args:
        weld_type_above: Weld type above the line, a name `get_properties` returns (e.g. 'fillet', 'none')
        weld_type_below: Weld type below the line
        weld_prefix_above: Size prefix above the line (e.g. 'a' for throat thickness)
        weld_prefix_below: Size prefix below the line
        weld_size_above: Weld size above the line in mm
        weld_size_below: Weld size below the line in mm
        weld_length_above: Weld length above the line in mm, 0 for the full length
        weld_length_below: Weld length below the line in mm, 0 for the full length
        weld_edge_around: 'around' for a weld all around the connected part, otherwise 'edge'
        weld_workshop_site: Where the weld is made, 'workshop' or 'site'

    Returns:
        Tuples of (property name, Tekla attribute, value to write, error text if the value is invalid)
    """
    writes: list[tuple[str, str, Any, str | None]] = []
    for key, attr, type_name in (("weld_type_above", "TypeAbove", weld_type_above), ("weld_type_below", "TypeBelow", weld_type_below)):
        if type_name is not None:
            weld_type = resolve_weld_type(type_name)
            writes.append((key, attr, weld_type, None if weld_type is not None else f"Unknown weld type '{type_name}'"))
    for key, attr, prefix in (("weld_prefix_above", "PrefixAboveLine", weld_prefix_above), ("weld_prefix_below", "PrefixBelowLine", weld_prefix_below)):
        if prefix is not None:
            writes.append((key, attr, prefix, None))
    for key, attr, number in (
        ("weld_size_above", "SizeAbove", weld_size_above),
        ("weld_size_below", "SizeBelow", weld_size_below),
        ("weld_length_above", "LengthAbove", weld_length_above),
        ("weld_length_below", "LengthBelow", weld_length_below),
    ):
        if number is not None:
            reason = None if math.isfinite(number) and number >= 0 else f"Must be a finite number >= 0, got {number}"
            writes.append((key, attr, None if reason else float(number), reason))
    if weld_edge_around is not None:
        reason = None if weld_edge_around in ("edge", "around") else f"Must be 'edge' or 'around', got '{weld_edge_around}'"
        writes.append(("weld_edge_around", "AroundWeld", weld_edge_around == "around", reason))
    if weld_workshop_site is not None:
        reason = None if weld_workshop_site in ("workshop", "site") else f"Must be 'workshop' or 'site', got '{weld_workshop_site}'"
        writes.append(("weld_workshop_site", "ShopWeld", weld_workshop_site == "workshop", reason))
    return writes


class TeklaWeld(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures weld objects (`Weld` and `PolygonWeld`).
    """

    @property
    def size_above(self) -> float:
        """
        Returns the weld size above the line in mm.
        """
        return self.model_object.SizeAbove

    @property
    def size_below(self) -> float:
        """
        Returns the weld size below the line in mm.
        """
        return self.model_object.SizeBelow

    @property
    def prefix_above(self) -> str:
        """
        Returns the size prefix above the line (e.g. 'a' for throat thickness), or '' if none.
        """
        return self.model_object.PrefixAboveLine or ""

    @property
    def prefix_below(self) -> str:
        """
        Returns the size prefix below the line, or '' if none.
        """
        return self.model_object.PrefixBelowLine or ""

    @property
    def type_above(self) -> str:
        """
        Returns the weld type above the line, e.g. 'fillet' or 'none'.
        """
        return _weld_type_name(self.model_object.TypeAbove)

    @property
    def type_below(self) -> str:
        """
        Returns the weld type below the line, e.g. 'fillet' or 'none'.
        """
        return _weld_type_name(self.model_object.TypeBelow)

    @property
    def length_above(self) -> float:
        """
        Returns the weld length above the line in mm as set in the weld properties, 0 for the full length.
        """
        return self.model_object.LengthAbove

    @property
    def length_below(self) -> float:
        """
        Returns the weld length below the line in mm as set in the weld properties, 0 for the full length.
        """
        return self.model_object.LengthBelow

    @property
    def edge_around(self) -> str:
        """
        Returns 'around' for a weld all around the connected part, otherwise 'edge'.
        """
        return "around" if self.model_object.AroundWeld else "edge"

    @property
    def workshop_site(self) -> str:
        """
        Returns where the weld is made: 'workshop' or 'site'.
        """
        return "workshop" if self.model_object.ShopWeld else "site"

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets weld properties as dict.

        Args:
            resolved_report_props: Extra report property names, already resolved

        Returns:
            dict with the base properties and the weld type, size prefix, size and length per line side,
            plus edge/around and workshop/site
        """
        props = super().get_properties(resolved_report_props)
        props.update(
            {
                "weld_type_above": self.type_above,
                "weld_prefix_above": self.prefix_above,
                "weld_size_above": self.size_above,
                "weld_length_above": self.length_above,
                "weld_type_below": self.type_below,
                "weld_prefix_below": self.prefix_below,
                "weld_size_below": self.size_below,
                "weld_length_below": self.length_below,
                "weld_edge_around": self.edge_around,
                "weld_workshop_site": self.workshop_site,
            }
        )
        return props

    def set_properties(
        self,
        weld_type_above: str | None = None,
        weld_type_below: str | None = None,
        weld_prefix_above: str | None = None,
        weld_prefix_below: str | None = None,
        weld_size_above: float | None = None,
        weld_size_below: float | None = None,
        weld_length_above: float | None = None,
        weld_length_below: float | None = None,
        weld_edge_around: Literal["edge", "around"] | None = None,
        weld_workshop_site: Literal["workshop", "site"] | None = None,
        phase: int | None = None,
        user_properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Sets properties on the weld.

        Args:
            weld_type_above: Weld type above the line, a name `get_properties` returns (e.g. 'fillet', 'none')
            weld_type_below: Weld type below the line
            weld_prefix_above: Size prefix above the line (e.g. 'a' for throat thickness)
            weld_prefix_below: Size prefix below the line
            weld_size_above: Weld size above the line in mm
            weld_size_below: Weld size below the line in mm
            weld_length_above: Weld length above the line in mm, 0 for the full length
            weld_length_below: Weld length below the line in mm, 0 for the full length
            weld_edge_around: 'around' for a weld all around the connected part, otherwise 'edge'
            weld_workshop_site: Where the weld is made, 'workshop' or 'site'
            phase: Phase number
            user_properties: UDA names and values

        Returns:
            Summary of changes made per property, plus a list of per-property errors
        """
        changes: dict[str, int] = {
            "weld_type_above": 0,
            "weld_type_below": 0,
            "weld_prefix_above": 0,
            "weld_prefix_below": 0,
            "weld_size_above": 0,
            "weld_size_below": 0,
            "weld_length_above": 0,
            "weld_length_below": 0,
            "weld_edge_around": 0,
            "weld_workshop_site": 0,
            "phase": 0,
            "udas": 0,
        }
        errors: list[dict[str, str]] = []

        writes = weld_attribute_writes(
            weld_type_above=weld_type_above,
            weld_type_below=weld_type_below,
            weld_prefix_above=weld_prefix_above,
            weld_prefix_below=weld_prefix_below,
            weld_size_above=weld_size_above,
            weld_size_below=weld_size_below,
            weld_length_above=weld_length_above,
            weld_length_below=weld_length_below,
            weld_edge_around=weld_edge_around,
            weld_workshop_site=weld_workshop_site,
        )

        for key, attr, value, reason in writes:
            if reason is None:
                reason = self._write_and_modify({attr: value})
            if reason is None:
                changes[key] = 1
            else:
                errors.append({"property": key, "reason": reason})

        if phase is not None:
            try:
                reason = self._set_phase(phase)
            except Exception as e:
                reason = str(e)
            if reason is None:
                changes["phase"] = 1
            else:
                errors.append({"property": "phase", "reason": reason})

        if user_properties:
            for key, value in user_properties.items():
                try:
                    if self.set_user_property(key, value):
                        changes["udas"] += 1
                    else:
                        errors.append({"property": f"uda:{key}", "reason": "SetUserProperty returned False"})
                except Exception as e:
                    errors.append({"property": f"uda:{key}", "reason": str(e)})

        return {**changes, "errors": errors}


class TeklaAssembly(TeklaModelObject):
    """
    A wrapper class around the Tekla Structures Assembly object.
    """

    @property
    def position(self) -> str:
        """
        Returns the position number of the assembly.
        """
        return str(self.get_report_property("ASSEMBLY_POS"))

    @property
    def name(self) -> str:
        """
        Returns the name of the assembly.
        """
        return self.model_object.Name

    @name.setter
    def name(self, value: str) -> None:
        """
        Sets the name of the assembly.
        """
        self._set_property("Name", value)

    @property
    def assembly_number(self) -> NumberingSeries:
        """
        Returns the assembly numbering series.
        """
        ns = self.model_object.AssemblyNumber
        return NumberingSeries(prefix=ns.Prefix, start_number=ns.StartNumber)

    @assembly_number.setter
    def assembly_number(self, value: NumberingSeries) -> None:
        """Sets the assembly numbering series."""
        reason = self._write_and_modify({"AssemblyNumber.Prefix": value.prefix, "AssemblyNumber.StartNumber": value.start_number})
        if reason is not None:
            raise RuntimeError(reason)

    @property
    def main_part(self) -> TeklaModelObject:
        """
        Returns the main part of the assembly.

        Raises:
            ValueError: If the main part is not available.
        """
        main_part = wrap_model_object(self._model_object.GetMainPart())
        if main_part is None:
            raise ValueError("Main part is not available")
        return main_part

    def is_embedded_detail(self, main_part: TeklaModelObject | None = None) -> bool:
        """
        Return True if this assembly is an embedded detail,
        identified by its main part's `tekla_class`.

        Args:
            main_part: This assembly's main part if the caller already fetched it

        Returns:
            True if an embedded detail

        Raises:
            ValueError: If the main part is not available.
        """
        if main_part is None:
            main_part = self.main_part
        return isinstance(main_part, TeklaPart) and main_part.tekla_class in EMBEDDED_DETAILS_CLASSES

    @property
    def weight(self) -> tuple[float, float]:
        """
        Calculate the weight breakdown of a given Tekla assembly.

        This function returns two weight values:
        - The total weight of the element, including its main part, secondary parts, and subassemblies.
        - The total weight of all reinforcement bars associated with the main part, secondary parts, and any rebar subassemblies.
        """
        main_part = self.main_part
        weight_main_part = float(main_part.get_report_property("WEIGHT"))

        weight_secondaries = 0.0
        weight_subassemblies = 0.0
        weight_rebars = 0.0

        for rebar in wrap_model_objects(main_part.model_object.GetReinforcements()):
            weight_rebar = rebar.get_report_property("WEIGHT_TOTAL")
            weight_rebars += float(weight_rebar)

        for secondary in wrap_model_objects(self.model_object.GetSecondaries()):
            weight_secondary = secondary.get_report_property("WEIGHT")
            weight_secondaries += float(weight_secondary)

            for rebar in wrap_model_objects(secondary.model_object.GetReinforcements()):
                weight_rebar = rebar.get_report_property("WEIGHT_TOTAL")
                weight_rebars += float(weight_rebar)

        for subassembly in wrap_model_objects(self.model_object.GetSubAssemblies()):
            weight_sub = subassembly.get_report_property("WEIGHT")
            try:
                rebar_type = subassembly.get_report_property("REBAR_ASSEMBLY_TYPE")
            except AttributeError:
                rebar_type = ""
            if rebar_type:
                weight_rebars += float(weight_sub)
            else:
                weight_subassemblies += float(weight_sub)

        total_parts_weight = weight_main_part + weight_secondaries + weight_subassemblies

        return total_parts_weight, weight_rebars

    def get_top_level_assembly(self) -> "TeklaAssembly":
        """
        Gets the top assembly for the given assembly.

        Returns:
            Top-level assembly
        """
        return _get_top_assembly(self._model_object)

    def get_top_level_parts(self) -> list[TeklaPart]:
        """
        Returns the top-level parts of this assembly (main + secondaries).

        Does not recurse into subassemblies - only the parts directly owned
        by this assembly are returned.

        Returns:
            Main and secondary parts
        """
        parts: list[TeklaPart] = []
        try:
            mp = self.main_part
            if isinstance(mp, TeklaPart):
                parts.append(mp)
        except ValueError:
            logger.warning("Assembly has no main part - using secondaries only")
        try:
            secondaries = self.model_object.GetSecondaries()
        except Exception:
            logger.warning("Failed to get secondaries for assembly")
            return parts
        for sec in wrap_model_objects(secondaries):
            if isinstance(sec, TeklaPart):
                parts.append(sec)
        return parts

    def get_all_parts(self, include_embeds: bool = True) -> list[TeklaPart]:
        """
        Returns the parts of this assembly and of all its subassemblies.

        Only `TeklaPart` objects are returned. Reinforcement, welds and boolean operations
        are never included, also when a rebar subassembly holds them.

        Args:
            include_embeds: If False, embedded-detail subassemblies and parts of an
                embedded-detail class are left out, e.g. to keep only the layers of a cast unit.
                An assembly that is itself an embedded detail always returns all its parts

        Returns:
            Parts of the main part, secondaries and subassemblies
        """
        if not include_embeds:
            try:
                # An embed the caller asked for directly is wanted, only embeds inside it are filtered
                if self.is_embedded_detail():
                    include_embeds = True
            except ValueError:
                logger.debug("Assembly %s has no main part, filtering embeds among its children", self.guid)
        return self._collect_parts(include_embeds)

    def _collect_parts(self, include_embeds: bool) -> list[TeklaPart]:
        """
        Collect the parts of this assembly and its subassemblies recursively.

        Args:
            include_embeds: If False, embedded-detail subassemblies and parts of an embedded-detail class are left out

        Returns:
            Parts of the main part, secondaries and subassemblies
        """
        parts = [part for part in self.get_top_level_parts() if include_embeds or part.tekla_class not in EMBEDDED_DETAILS_CLASSES]
        for subassembly in wrap_model_objects(self.model_object.GetSubAssemblies()):
            if not isinstance(subassembly, TeklaAssembly):
                continue
            if not include_embeds:
                try:
                    if subassembly.is_embedded_detail():
                        continue
                except ValueError:
                    logger.debug("Subassembly %s has no main part, checking its children", subassembly.guid)
            parts.extend(subassembly._collect_parts(include_embeds))
        return parts

    def get_all_children(self, include_all: bool = True) -> list[ModelObject]:
        """
        Returns all model objects belonging to this assembly.

        Args:
            include_all: If True, includes welds, reinforcements, secondaries, subassemblies.
                If False, returns only the parts, see `get_all_parts`.

        Returns:
            Child model objects
        """
        if not include_all:
            return [part.model_object for part in self.get_all_parts()]

        objects = []
        stack = [self._model_object]

        while stack:
            current = stack.pop()

            if isinstance(current, Assembly):
                main = current.GetMainPart()
                if main:
                    objects.extend(TeklaPart(main).get_all_children(include_all))

                secondaries = current.GetSecondaries()
                for sec in secondaries:
                    objects.extend(TeklaPart(sec).get_all_children(include_all))

                subs = current.GetSubAssemblies()
                for sub in subs:
                    stack.append(sub)

            elif isinstance(current, Part):
                if include_all:
                    objects.extend(TeklaPart(current).get_all_children(include_all))
                else:
                    objects.append(current)

        return objects

    def to_snapshot(self) -> AssemblySnapshot:
        """
        Creates a snapshot of the Assembly containing:
        - Report properties
        - User defined attributes (UDAs)
        - Main part
        - Secondaries
        - Subassemblies

        Returns:
            Assembly snapshot
        """
        return SnapshotBuilder.build_assembly_snapshot(self)

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets element properties for Assembly.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Element properties
        """
        props = super().get_properties(resolved_report_props)
        props["position"] = self.position
        props["name"] = self.name
        props["assembly_prefix"] = self.assembly_number.prefix
        props["assembly_start_number"] = self.assembly_number.start_number
        return props

    def set_properties(
        self,
        name: str | None = None,
        assembly_prefix: str | None = None,
        assembly_start_number: int | None = None,
        phase: int | None = None,
        user_properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Sets properties on the assembly.

        Args:
            name: Assembly name
            assembly_prefix: Assembly number prefix
            assembly_start_number: Assembly start number
            phase: Phase number
            user_properties: UDA names mapped to values

        Returns:
            Change counts and per-property errors
        """
        changes: dict[str, int] = {
            "name": 0,
            "assembly_prefix": 0,
            "assembly_start_number": 0,
            "phase": 0,
            "udas": 0,
        }
        errors: list[dict[str, str]] = []

        if name is not None:
            try:
                self.name = name
                changes["name"] = 1
            except Exception as e:
                errors.append({"property": "name", "reason": str(e)})

        if assembly_prefix is not None:
            reason = self._write_and_modify({"AssemblyNumber.Prefix": assembly_prefix})
            if reason is None:
                changes["assembly_prefix"] = 1
            else:
                errors.append({"property": "assembly_prefix", "reason": reason})

        if assembly_start_number is not None:
            reason = self._write_and_modify({"AssemblyNumber.StartNumber": assembly_start_number})
            if reason is None:
                changes["assembly_start_number"] = 1
            else:
                errors.append({"property": "assembly_start_number", "reason": reason})

        if phase is not None:
            try:
                reason = self._set_phase(phase)
            except Exception as e:
                reason = str(e)
            if reason is None:
                changes["phase"] = 1
            else:
                errors.append({"property": "phase", "reason": reason})

        if user_properties:
            for key, value in user_properties.items():
                try:
                    if self.set_user_property(key, value):
                        changes["udas"] += 1
                    else:
                        errors.append({"property": f"uda:{key}", "reason": "SetUserProperty returned False"})
                except Exception as e:
                    errors.append({"property": f"uda:{key}", "reason": str(e)})

        return {**changes, "errors": errors}


class TeklaPart(TeklaModelObject, SolidGeometryMixin):
    """
    A wrapper class around the Tekla Structures Part object.
    """

    @overload
    def get_solid(self) -> Solid: ...

    @overload
    def get_solid(self, creation_type: Solid.SolidCreationTypeEnum) -> Solid: ...
    def get_solid(self, creation_type: Solid.SolidCreationTypeEnum = None) -> Solid:
        """
        Returns the solid of the part.
        Pass a SolidCreationTypeEnum for a specific solid type.

        Args:
            creation_type: Solid type, default if None

        Returns:
            The part's solid
        """
        if creation_type is None:
            return self.model_object.GetSolid()

        return self.model_object.GetSolid(creation_type)

    @property
    def position(self) -> str:
        """
        Returns the position number of the part.
        """
        return str(self.get_report_property("PART_POS"))

    @property
    def name(self) -> str:
        """
        Returns the name of the part.
        """
        return self.model_object.Name

    @name.setter
    def name(self, value: str) -> None:
        """Sets the name of the part."""
        self._set_property("Name", value)

    @property
    def profile(self) -> str:
        """
        Returns the profile of the part.
        """
        return self.model_object.Profile.ProfileString

    @profile.setter
    def profile(self, value: str) -> None:
        """Sets the profile of the part."""
        self._set_property("Profile.ProfileString", value)

    @property
    def material(self) -> str:
        """
        Returns the material of the part.
        """
        return self.model_object.Material.MaterialString

    @material.setter
    def material(self, value: str) -> None:
        """Sets the material of the part."""
        self._set_property("Material.MaterialString", value)

    @property
    def finish(self) -> str:
        """
        Returns the finish of the part.
        """
        return self.model_object.Finish

    @finish.setter
    def finish(self, value: str) -> None:
        """Sets the finish of the part."""
        self._set_property("Finish", value)

    @property
    def tekla_class(self) -> int:
        """
        Returns the Tekla class of the part as an integer.

        Tekla exposes Class as a string, but semantically it is a numeric
        category. Non-numeric values are normalized to 0.
        """
        try:
            return int(self.model_object.Class)
        except (TypeError, ValueError):
            return 0

    @tekla_class.setter
    def tekla_class(self, value: int | str) -> None:
        """Sets the Tekla class of the part."""
        self._set_property("Class", str(value))

    @property
    def part_number(self) -> NumberingSeries:
        """
        Returns the part numbering series.
        """
        ns = self.model_object.PartNumber
        return NumberingSeries(prefix=ns.Prefix, start_number=ns.StartNumber)

    @part_number.setter
    def part_number(self, value: NumberingSeries) -> None:
        """Sets the part numbering series."""
        reason = self._write_and_modify({"PartNumber.Prefix": value.prefix, "PartNumber.StartNumber": value.start_number})
        if reason is not None:
            raise RuntimeError(reason)

    @property
    def assembly_number(self) -> NumberingSeries:
        """
        Returns the assembly numbering series.
        """
        ns = self.model_object.AssemblyNumber
        return NumberingSeries(prefix=ns.Prefix, start_number=ns.StartNumber)

    @assembly_number.setter
    def assembly_number(self, value: NumberingSeries) -> None:
        """Sets the assembly numbering series."""
        reason = self._write_and_modify({"AssemblyNumber.Prefix": value.prefix, "AssemblyNumber.StartNumber": value.start_number})
        if reason is not None:
            raise RuntimeError(reason)

    @property
    def weight(self) -> tuple[float, float]:
        """
        Calculate the weight breakdown of a given part.

        This function returns two weight values:
        - The total weight of the element.
        - The total weight of all reinforcement bars associated with the element.
        """
        weight_main_part = float(self.get_report_property("WEIGHT"))

        weight_rebars = 0.0
        for rebar in wrap_model_objects(self.model_object.GetReinforcements()):
            weight_rebar = rebar.get_report_property("WEIGHT_TOTAL")
            weight_rebars += float(weight_rebar)

        return weight_main_part, weight_rebars

    def get_top_level_assembly(self) -> TeklaAssembly | None:
        """
        Gets the part's containing assembly and walk up to the top.

        Returns:
            Top-level assembly, or None
        """
        assembly = self._model_object.GetAssembly()
        if assembly is None:
            logger.warning("No assembly found for part %s.", self.guid)
            return None
        return _get_top_assembly(assembly)

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets element properties including position for Part.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Element properties
        """
        props = super().get_properties(resolved_report_props)
        props["position"] = self.position
        props["name"] = self.name
        props["profile"] = self.profile
        props["material"] = self.material
        props["finish"] = self.finish
        props["tekla_class"] = self.tekla_class
        part_number = self.part_number
        assembly_number = self.assembly_number
        props["part_prefix"] = part_number.prefix
        props["part_start_number"] = part_number.start_number
        props["assembly_prefix"] = assembly_number.prefix
        props["assembly_start_number"] = assembly_number.start_number
        return props

    def has_spatial_overlap(self, other: SolidGeometryMixin) -> bool:
        """
        Checks whether the bounding boxes of this Tekla part and another SolidGeometryMixin object intersect.

        Args:
            other: Object to test against

        Returns:
            True if the boxes intersect
        """
        box_self = BoundingBox.from_solid(self.get_solid())
        box_other = BoundingBox.from_solid(other.get_solid())
        return box_self is not None and box_other is not None and box_self.overlaps(box_other, 0.0)

    def add_cut(self, cutting_part: TeklaPart, delete_cutting_part: bool = False) -> bool:
        """
        Attempts to perform a boolean cut operation on this Tekla part using a TeklaPart as the cutting part.

        The method first checks for self-cutting and spatial overlap between the objects. If valid, it sets the cutting part
        as a Boolean operator and performs the cut. It then compares the volume before and after the operation to verify
        that the cut had an effect. A cut that did not reduce the volume is removed again, so a False result never leaves
        a boolean behind. Optionally deletes the cutting part from the model if the cut was successful.

        Args:
            cutting_part: Part to cut with
            delete_cutting_part: Delete the cutter after a successful cut

        Returns:
            True if the cut reduced the volume
        """
        if self.model_object is None or cutting_part.model_object is None:
            logger.warning("Boolean cut skipped: one or both model objects are None")
            return False

        if self.id == cutting_part.id:
            logger.warning("Boolean cut skipped: self-cutting detected")
            return False

        if not self.has_spatial_overlap(cutting_part):
            logger.warning("Boolean cut skipped: no spatial overlap")
            return False

        volume_before = float(self.get_report_property("VOLUME"))

        original_class = cutting_part.model_object.Class
        cutting_part.model_object.Class = BooleanPart.BooleanOperativeClassName

        boolean_cut = BooleanPart()
        boolean_cut.Father = self.model_object
        boolean_cut.SetOperativePart(cutting_part.model_object)
        boolean_cut.Type = BooleanPart.BooleanTypeEnum.BOOLEAN_CUT

        try:
            inserted = boolean_cut.Insert()
        finally:
            cutting_part.model_object.Class = original_class

        if not inserted:
            logger.debug("Boolean cut insertion failed")
            return False

        volume_after = float(self.get_report_property("VOLUME"))
        if volume_after >= volume_before:
            # The cut had no effect, remove it so the model matches the reported failure
            if not boolean_cut.Delete():
                logger.warning("Ineffective boolean cut on %s could not be removed", self.guid)
            logger.debug("Boolean cut removed: volume did not drop (before: %s, after: %s)", volume_before, volume_after)
            return False

        if delete_cutting_part:
            guid = cutting_part.guid
            if cutting_part.delete():
                logger.debug("Cutting part %s deleted after boolean cut", guid)

        logger.debug("Boolean cut successful. Volume before: %s, after: %s", volume_before, volume_after)
        return True

    def get_all_children(self, include_all: bool = True) -> list[ModelObject]:
        """
        Returns all model objects belonging to this part.

        Args:
            include_all: If True, includes welds and reinforcements.

        Returns:
            The part and its child objects
        """
        objects = [self._model_object]

        if include_all:
            welds = self._model_object.GetWelds()
            while welds.MoveNext():
                objects.append(welds.Current)

            reinfs = self._model_object.GetReinforcements()
            while reinfs.MoveNext():
                objects.append(reinfs.Current)

        return objects

    def to_snapshot(self) -> PartSnapshot:
        """
        Creates a snapshot of the Part containing:
        - Report properties
        - User defined attributes (UDAs)
        - Cutparts (boolean operations)
        - Reinforcements (rebar groups, meshes, strands)
        - Welds

        Returns:
            Part snapshot
        """
        return SnapshotBuilder.build_part_snapshot(self)

    def set_properties(
        self,
        name: str | None = None,
        profile: str | None = None,
        material: str | None = None,
        tekla_class: int | None = None,
        finish: str | None = None,
        phase: int | None = None,
        part_prefix: str | None = None,
        part_start_number: int | None = None,
        assembly_prefix: str | None = None,
        assembly_start_number: int | None = None,
        user_properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Sets properties on the part.

        Args:
            name: Part name
            profile: Profile string
            material: Material grade
            tekla_class: Tekla class number
            finish: Finish name
            phase: Phase number
            part_prefix: Part number prefix
            part_start_number: Part start number
            assembly_prefix: Assembly number prefix
            assembly_start_number: Assembly start number
            user_properties: UDA names mapped to values

        Returns:
            Change counts and per-property errors
        """
        changes: dict[str, int] = {
            "name": 0,
            "profile": 0,
            "material": 0,
            "tekla_class": 0,
            "finish": 0,
            "phase": 0,
            "part_prefix": 0,
            "part_start_number": 0,
            "assembly_prefix": 0,
            "assembly_start_number": 0,
            "udas": 0,
        }
        errors: list[dict[str, str]] = []

        if name is not None:
            try:
                self.name = name
                changes["name"] = 1
            except Exception as e:
                errors.append({"property": "name", "reason": str(e)})

        if profile is not None:
            try:
                self.profile = profile
                changes["profile"] = 1
            except Exception as e:
                errors.append({"property": "profile", "reason": str(e)})

        if material is not None:
            try:
                self.material = material
                changes["material"] = 1
            except Exception as e:
                errors.append({"property": "material", "reason": str(e)})

        if tekla_class is not None:
            try:
                self.tekla_class = tekla_class
                changes["tekla_class"] = 1
            except Exception as e:
                errors.append({"property": "tekla_class", "reason": str(e)})

        if finish is not None:
            try:
                self.finish = finish
                changes["finish"] = 1
            except Exception as e:
                errors.append({"property": "finish", "reason": str(e)})

        if part_prefix is not None:
            reason = self._write_and_modify({"PartNumber.Prefix": part_prefix})
            if reason is None:
                changes["part_prefix"] = 1
            else:
                errors.append({"property": "part_prefix", "reason": reason})

        if part_start_number is not None:
            reason = self._write_and_modify({"PartNumber.StartNumber": part_start_number})
            if reason is None:
                changes["part_start_number"] = 1
            else:
                errors.append({"property": "part_start_number", "reason": reason})

        if assembly_prefix is not None:
            reason = self._write_and_modify({"AssemblyNumber.Prefix": assembly_prefix})
            if reason is None:
                changes["assembly_prefix"] = 1
            else:
                errors.append({"property": "assembly_prefix", "reason": reason})

        if assembly_start_number is not None:
            reason = self._write_and_modify({"AssemblyNumber.StartNumber": assembly_start_number})
            if reason is None:
                changes["assembly_start_number"] = 1
            else:
                errors.append({"property": "assembly_start_number", "reason": reason})

        if phase is not None:
            try:
                reason = self._set_phase(phase)
            except Exception as e:
                reason = str(e)
            if reason is None:
                changes["phase"] = 1
            else:
                errors.append({"property": "phase", "reason": reason})

        if user_properties:
            for key, value in user_properties.items():
                try:
                    if self.set_user_property(key, value):
                        changes["udas"] += 1
                    else:
                        errors.append({"property": f"uda:{key}", "reason": "SetUserProperty returned False"})
                except Exception as e:
                    errors.append({"property": f"uda:{key}", "reason": str(e)})

        return {**changes, "errors": errors}

    def apply_position(self, position: PositionInput | None):
        """
        Apply position settings to the part.

        Args:
            position: Position settings, or None

        Returns:
            This part
        """
        if not position:
            return self

        pos = self.model_object.Position
        pos.Plane = POSITION_PLANE_MAP.get(position.plane, Position.PlaneEnum.MIDDLE)
        pos.Depth = POSITION_DEPTH_MAP.get(position.depth, Position.DepthEnum.MIDDLE)
        pos.Rotation = POSITION_ROTATION_MAP.get(position.rotation, Position.RotationEnum.FRONT)

        pos.PlaneOffset = position.plane_offset
        pos.DepthOffset = position.depth_offset
        pos.RotationOffset = position.rotation_offset
        return self

    def finalize_placement(self, part_number, assembly_number):
        """
        Apply the numbering series and insert the part.

        Args:
            part_number: Part numbering series
            assembly_number: Assembly numbering series

        Returns:
            This part, or None if the insert failed
        """
        # Numbering set before the insert is saved with it. Set after, it needs a separate `Modify()`,
        # and a failed one would leave a placed part without its numbering while reporting success
        if assembly_number:
            self.model_object.AssemblyNumber.Prefix = assembly_number.prefix
            self.model_object.AssemblyNumber.StartNumber = assembly_number.start_number
        if part_number:
            self.model_object.PartNumber.Prefix = part_number.prefix
            self.model_object.PartNumber.StartNumber = part_number.start_number
        if self.model_object.Insert():
            return self
        return None


class TeklaBeam(TeklaPart):
    """
    Wrapper around Tekla Beam object.

    Inherits from TeklaPart.
    """

    def __init__(self, beam: Beam | None = None):
        """
        Wrap a Tekla beam.

        Args:
            beam: Tekla beam to wrap
        """
        super().__init__(beam)
        self._beam = beam

    @property
    def start_point(self) -> Point:
        """Returns the start point of the beam."""
        return self.model_object.StartPoint

    @start_point.setter
    def start_point(self, value: Point) -> None:
        """Sets the start point of the beam."""
        self._set_property("StartPoint", value)

    @property
    def end_point(self) -> Point:
        """Returns the end point of the beam."""
        return self.model_object.EndPoint

    @end_point.setter
    def end_point(self, value: Point) -> None:
        """Sets the end point of the beam."""
        self._set_property("EndPoint", value)

    @property
    def start_point_offset(self) -> Offset:
        """Returns the start point offset of the beam."""
        return self.model_object.StartPointOffset

    @start_point_offset.setter
    def start_point_offset(self, value: OffsetInput) -> None:
        """Sets the start point offset of the beam."""
        offset = self.model_object.StartPointOffset
        offset.Dx = value.dx
        offset.Dy = value.dy
        offset.Dz = value.dz
        self.modify()

    @property
    def end_point_offset(self) -> Offset:
        """Returns the end point offset of the beam."""
        return self.model_object.EndPointOffset

    @end_point_offset.setter
    def end_point_offset(self, value: OffsetInput) -> None:
        """Sets the end point offset of the beam."""
        offset = self.model_object.EndPointOffset
        offset.Dx = value.dx
        offset.Dy = value.dy
        offset.Dz = value.dz
        self.modify()

    def set_end_points(self, start: Point, end: Point) -> str | None:
        """
        Set both end points and save them, restoring the old ones on failure.

        Args:
            start: New start point
            end: New end point

        Returns:
            None on success, otherwise the reason the write failed
        """
        return self._write_and_modify({"StartPoint": start, "EndPoint": end})

    def apply_defaults(self, beam_type: BeamType) -> "TeklaBeam":
        """
        Apply default position settings based on beam type.

        Args:
            beam_type: Beam, column or panel

        Returns:
            This beam
        """
        if beam_type == BeamType.COLUMN:
            self.model_object.Position.Depth = Position.DepthEnum.MIDDLE
            self.model_object.Position.Rotation = Position.RotationEnum.FRONT
            self.model_object.Position.Plane = Position.PlaneEnum.MIDDLE
        elif beam_type == BeamType.PANEL or beam_type == BeamType.BEAM:
            self.model_object.Position.Depth = Position.DepthEnum.FRONT
            self.model_object.Position.Rotation = Position.RotationEnum.TOP
            self.model_object.Position.Plane = Position.PlaneEnum.MIDDLE
        return self

    @staticmethod
    def create(
        start_point: PointInput,
        end_point: PointInput,
        profile: str,
        material: str,
        tekla_class: int,
        name: str | None = None,
        position: PositionInput | None = None,
        beam_type: BeamType = BeamType.BEAM,
        start_point_offset: OffsetInput | None = None,
        end_point_offset: OffsetInput | None = None,
        part_number: NumberingSeries | None = None,
        assembly_number: NumberingSeries | None = None,
    ) -> "TeklaBeam" | None:
        """
        Create and insert a new beam.

        Args:
            start_point: Start point
            end_point: End point
            profile: Profile name
            material: Material grade
            tekla_class: Tekla class number
            name: Element name (optional)
            position: Position settings (optional)
            beam_type: Type of beam - Beam, Column, or Panel (default: Beam)
            start_point_offset: Start point offset (optional)
            end_point_offset: End point offset (optional)
            part_number: NumberingSeries for part numbering (optional)
            assembly_number: NumberingSeries for assembly numbering (optional)

        Returns:
            TeklaBeam: The created beam wrapper, or None if the insert failed
        """
        beam = Beam()
        beam.StartPoint = Point(start_point.x, start_point.y, start_point.z)
        beam.EndPoint = Point(end_point.x, end_point.y, end_point.z)
        beam.Profile.ProfileString = profile
        beam.Material.MaterialString = material
        beam.Class = str(tekla_class)
        if name:
            beam.Name = name

        if start_point_offset:
            beam.StartPointOffset.Dx = start_point_offset.dx
            beam.StartPointOffset.Dy = start_point_offset.dy
            beam.StartPointOffset.Dz = start_point_offset.dz

        if end_point_offset:
            beam.EndPointOffset.Dx = end_point_offset.dx
            beam.EndPointOffset.Dy = end_point_offset.dy
            beam.EndPointOffset.Dz = end_point_offset.dz

        tekla_beam = TeklaBeam(beam)
        tekla_beam.apply_position(position) if position else tekla_beam.apply_defaults(beam_type)
        return tekla_beam.finalize_placement(part_number, assembly_number)


class TeklaContourPlate(TeklaPart):
    """
    Wrapper around Tekla ContourPlate object.

    Inherits from TeklaPart.
    """

    def __init__(self, slab: ContourPlate | None = None):
        """
        Wrap a Tekla contour plate.

        Args:
            slab: Tekla contour plate to wrap
        """
        super().__init__(slab)
        self._slab = slab

    @property
    def contour_points(self) -> list[Point]:
        """Returns the contour points of the slab."""
        return list(self.model_object.Contour.ContourPoints)

    @contour_points.setter
    def contour_points(self, points: list[Point]) -> None:
        """Sets the contour points of the slab, replacing any existing points."""
        self.model_object.Contour.ContourPoints.Clear()
        for pt in points:
            contour_point = ContourPoint()
            contour_point.X = pt.X
            contour_point.Y = pt.Y
            contour_point.Z = pt.Z
            self.model_object.AddContourPoint(contour_point)
        self.modify()

    def set_contour(self, points: list[tuple[int | None, tuple[float, float, float]]]) -> str | None:
        """
        Replace the contour and save it, restoring the old one on failure.

        A point that keeps its source index keeps its chamfer. The points are new objects, so the old
        ones stay intact for the restore.

        Args:
            points: Pairs of the index of the current point the new point stands for (None for a new point) and its coordinates

        Returns:
            None on success, otherwise the reason the write failed
        """
        contour_points = self.model_object.Contour.ContourPoints
        previous = list(contour_points)
        edited = []
        for source, (x, y, z) in points:
            contour_point = ContourPoint()
            contour_point.X, contour_point.Y, contour_point.Z = x, y, z
            if source is not None and previous[source].Chamfer is not None:
                contour_point.Chamfer = previous[source].Chamfer
            edited.append(contour_point)
        # ContourPoints is read-only in the API, so the list is emptied and filled again
        try:
            contour_points.Clear()
            for contour_point in edited:
                self.model_object.AddContourPoint(contour_point)
            if self.modify():
                return None
            reason = "Modify() failed"
        except Exception as e:
            reason = str(e)
        try:
            contour_points.Clear()
            for contour_point in previous:
                self.model_object.AddContourPoint(contour_point)
        except Exception as e:
            logger.warning("Could not restore the contour of %s after a failed write: %s", self.guid, str(e))
        return reason

    def apply_defaults(self) -> "TeklaContourPlate":
        """
        Apply default position settings for a slab.

        Returns:
            This plate
        """
        self.model_object.Position.Depth = Position.DepthEnum.MIDDLE
        self.model_object.Position.Rotation = Position.RotationEnum.TOP
        self.model_object.Position.Plane = Position.PlaneEnum.MIDDLE
        return self

    @staticmethod
    def create(
        points: list[PointInput],
        profile: str,
        material: str,
        tekla_class: int,
        name: str | None = None,
        position: PositionInput | None = None,
        part_number: NumberingSeries | None = None,
        assembly_number: NumberingSeries | None = None,
    ) -> "TeklaContourPlate" | None:
        """
        Create and insert a new slab.

        Args:
            points: List of contour points defining slab outline
            profile: Profile/thickness (e.g. '200', '300')
            material: Material grade
            tekla_class: Tekla class number
            name: Element name (optional)
            position: Position settings (optional)
            part_number: NumberingSeries for part numbering (optional)
            assembly_number: NumberingSeries for assembly numbering (optional)

        Returns:
            TeklaContourPlate: The created slab wrapper
        """
        slab = ContourPlate()
        slab.Profile.ProfileString = profile
        slab.Material.MaterialString = material
        slab.Class = str(tekla_class)
        if name:
            slab.Name = name

        for pt in points:
            contour_point = ContourPoint()
            contour_point.X = pt.x
            contour_point.Y = pt.y
            contour_point.Z = pt.z
            slab.AddContourPoint(contour_point)

        tekla_slab = TeklaContourPlate(slab)
        tekla_slab.apply_position(position) if position else tekla_slab.apply_defaults()
        return tekla_slab.finalize_placement(part_number, assembly_number)


class TeklaReinforcement(TeklaModelObject, SolidGeometryMixin):
    """
    A wrapper class around the Tekla Structures Reinforcement object.
    """

    @property
    def position(self) -> str:
        """
        Returns the position number of the reinforcement element.
        """
        return str(self.get_report_property("REBAR_POS"))

    @property
    def name(self) -> str:
        """
        Returns the name of the reinforcement element.
        """
        return self.model_object.Name

    @name.setter
    def name(self, value: str) -> None:
        """
        Sets the name of the reinforcement element.
        """
        self._set_property("Name", value)

    @property
    def grade(self) -> str:
        """
        Returns the grade of the reinforcement element.
        """
        return self.model_object.Grade

    @property
    def size(self) -> str | None:
        """
        Returns the bar size, or None for reinforcement types without one (e.g. 'RebarMesh').
        """
        return getattr(self.model_object, "Size", None)

    @property
    def tekla_class(self) -> int:
        """
        Returns the Tekla class of the reinforcement element as an integer.

        Tekla exposes Class as a string, but semantically it is a numeric
        category. Non-numeric values are normalized to 0.
        """
        try:
            return int(self.model_object.Class)
        except (TypeError, ValueError):
            return 0

    @tekla_class.setter
    def tekla_class(self, value: int | str) -> None:
        """
        Sets the Tekla class of the reinforcement element.
        """
        self._set_property("Class", str(value))

    def get_sample_points(self) -> FloatArray:
        """
        Return points along every leg of every bar, for containment tests.

        Bar geometries follow the real bars of groups and meshes and their bends,
        which one point on the solid's bounding box does not.

        Returns:
            Points in the current work plane, shape (n, 3), empty if Tekla returns no geometry
        """
        chunks = [polyline_sample_points([(p.X, p.Y, p.Z) for p in geometry.Shape.Points]) for geometry in self.model_object.GetRebarGeometries(True)]
        return np.concatenate(chunks) if chunks else np.empty((0, 3))

    @property
    def father(self) -> TeklaModelObject | None:
        """
        The part the reinforcement element is attached to.
        """
        raw = self.model_object.Father
        if raw is None:
            return None
        return wrap_model_object(raw)

    @father.setter
    def father(self, value: TeklaModelObject | None) -> None:
        """
        Sets the father part of this reinforcement element.
        """
        self.model_object.Father = value.model_object if value is not None else None
        self.modify()

    @property
    def rebar_number(self) -> NumberingSeries:
        """
        Returns the numbering series of the reinforcement.
        """
        ns = self.model_object.NumberingSeries
        return NumberingSeries(prefix=ns.Prefix, start_number=ns.StartNumber)

    def get_top_level_assembly(self) -> TeklaAssembly | None:
        """
        Returns the top-level assembly of the reinforcement's father part.

        Returns:
            Top-level assembly, or None
        """
        host = self.father
        if host is None:
            logger.warning("No Father found for reinforcement %s.", self.guid)
            return None
        return host.get_top_level_assembly()

    def get_properties(self, resolved_report_props: list[str] | None = None) -> dict[str, Any]:
        """
        Gets element properties for Reinforcement.

        Args:
            resolved_report_props: Resolved report property names

        Returns:
            Element properties
        """
        props = super().get_properties(resolved_report_props)
        props["position"] = self.position
        props["name"] = self.name
        props["tekla_class"] = self.tekla_class
        props["rebar_type"] = type(self.model_object).__name__
        rebar_number = self.rebar_number
        props["rebar_prefix"] = rebar_number.prefix
        props["rebar_start_number"] = rebar_number.start_number
        father = self.father
        props["father_guid"] = father.guid if father is not None else None
        return props

    def to_snapshot(self) -> ReinforcementSnapshot:
        """
        Creates a typed snapshot of this reinforcement object.

        Returns:
            Snapshot with report properties, UDAs, father GUID and rebar type
        """
        return SnapshotBuilder.build_reinforcement_snapshot(self)
