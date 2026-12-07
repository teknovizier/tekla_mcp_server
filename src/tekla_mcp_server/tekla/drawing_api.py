"""
Reflection core for the drawing object tools.

Gives every drawing tool one way to:
- find a `Tekla.Structures.Drawing*` type by name and describe its members,
- address a drawing object by a handle ('Text_48211') and find it again,
- convert JSON arguments to .NET values for a given parameter type,
- pick a method or constructor overload that fits the arguments and call it,
- read and write members by dotted path ('Attributes.Font.Height'),
- turn .NET results back into JSON.

Tools whose exact 2025 signature cannot be confirmed offline go through
`invoke_static` / `invoke_method` / `construct`, so a signature that differs from
the docs is found at run time; when nothing fits, the error lists the real overloads.

Only `tekla/loader.py` is used for Tekla and .NET types (AGENTS.md rule).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from tekla_mcp_server.drawing_layout import (
    is_handle_reference,
    is_point_like,
    make_handle,
    normalize_point,
    parse_handle,
    split_member_path,
    wildcard_match,
)
from tekla_mcp_server.init import logger
from tekla_mcp_server.tekla.loader import (
    AABB,
    ArrayList,
    BindingFlags,
    DrawingHandler,
    Identifier,
    Point,
    PointList,
    SystemArray,
    SystemEnum,
    SystemObject,
    SystemType,
    Vector,
)

DRAWING_NAMESPACE = "Tekla.Structures.Drawing"

_PUBLIC_INSTANCE = BindingFlags.Public | BindingFlags.Instance
_PUBLIC_ALL = BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static
_NONPUBLIC_INSTANCE = BindingFlags.NonPublic | BindingFlags.Instance

# Members every .NET object has - left out of descriptions and JSON dumps
_OBJECT_MEMBERS = frozenset({"GetType", "ToString", "Equals", "GetHashCode", "ReferenceEquals", "MemberwiseClone", "Finalize"})
_MAX_LIST_ITEMS = 50
_MAX_OBJECT_MEMBERS = 60


class ConversionError(ValueError):
    """A JSON value cannot be converted to the .NET type a parameter needs."""


class NoMatchingOverloadError(ValueError):
    """No overload of a method or constructor accepts the given arguments."""


# --------------------------------------------------------------------------- types


@lru_cache(maxsize=1)
def drawing_types() -> tuple[Any, ...]:
    """
    All public types of the drawing namespaces, from the loaded Tekla.Structures.Drawing assembly.

    Returns:
        .NET Type objects whose namespace starts with 'Tekla.Structures.Drawing'
    """
    assembly = DrawingHandler().GetType().Assembly
    result = []
    for t in assembly.GetExportedTypes():
        ns = t.Namespace
        if ns is not None and str(ns).startswith(DRAWING_NAMESPACE):
            result.append(t)
    logger.info("drawing_api: indexed %d drawing types from %s", len(result), assembly.GetName().Name)
    return tuple(result)


def type_display_name(t: Any) -> str:
    """
    Readable full name: namespace-less, nested types joined by '.', generics as List<Mark>.

    Args:
        t: A .NET Type.

    Returns:
        e.g. 'Text.TextAttributes', 'List<Mark>', 'Double'
    """
    if t is None:
        return "void"
    if t.IsByRef:
        return type_display_name(t.GetElementType())
    if t.IsArray:
        return f"{type_display_name(t.GetElementType())}[]"
    if t.IsGenericType:
        base = str(t.Name).split("`")[0]
        args = ", ".join(type_display_name(a) for a in t.GetGenericArguments())
        return f"{base}<{args}>"
    full = str(t.FullName or t.Name)
    ns = str(t.Namespace or "")
    if ns and full.startswith(ns + "."):
        full = full[len(ns) + 1 :]
    return full.replace("+", ".")


def qualified_name(t: Any) -> str:
    """
    Namespace-qualified display name, e.g. 'Tekla.Structures.Drawing.Text.TextAttributes'.

    Args:
        t: A .NET Type.

    Returns:
        The qualified name.
    """
    return f"{t.Namespace}.{type_display_name(t)}" if t.Namespace else type_display_name(t)


def find_type(name: str) -> Any:
    """
    Find one drawing type by name.

    Accepts the short name ('LevelMark'), the nested display name ('Text.TextAttributes'),
    or the qualified name ('Tekla.Structures.Drawing.Automation.DrawingCreator').

    Args:
        name: Type name.

    Returns:
        The .NET Type.

    Raises:
        ValueError: If no type or several types match.
    """
    wanted = name.strip()
    by_qualified = [t for t in drawing_types() if qualified_name(t) == wanted]
    if by_qualified:
        return by_qualified[0]
    by_display = [t for t in drawing_types() if type_display_name(t) == wanted]
    if len(by_display) == 1:
        return by_display[0]
    by_short = [t for t in drawing_types() if str(t.Name) == wanted]
    candidates = by_display or by_short
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"No drawing API type named '{name}'. Use `describe_drawing_api` with a pattern to search.")
    names = sorted(qualified_name(t) for t in candidates)
    raise ValueError(f"'{name}' is ambiguous: {names}. Use the qualified name.")


def search_types(pattern: str, limit: int = 100) -> list[dict[str, str]]:
    """
    Search drawing types by name pattern.

    Args:
        pattern: Substring or wildcard pattern ('*Dimension*Attributes').
        limit: Max results.

    Returns:
        [{'name', 'namespace', 'kind'}] sorted by name.
    """
    hits = [t for t in drawing_types() if wildcard_match(type_display_name(t), pattern) or wildcard_match(qualified_name(t), pattern)]
    hits.sort(key=lambda t: type_display_name(t))
    return [{"name": type_display_name(t), "namespace": str(t.Namespace), "kind": type_kind(t)} for t in hits[:limit]]


def type_kind(t: Any) -> str:
    """
    'enum', 'interface', 'struct', 'abstract class' or 'class'.

    Args:
        t: A .NET Type.

    Returns:
        The kind word.
    """
    if t.IsEnum:
        return "enum"
    if t.IsInterface:
        return "interface"
    if t.IsValueType:
        return "struct"
    if t.IsAbstract:
        return "abstract class"
    return "class"


def _param_signature(p: Any) -> str:
    out = "out " if p.IsOut else ("ref " if p.ParameterType.IsByRef else "")
    return f"{out}{type_display_name(p.ParameterType)} {p.Name}"


def method_signature(m: Any) -> str:
    """
    One-line signature of a method or constructor.

    Args:
        m: MethodInfo or ConstructorInfo.

    Returns:
        e.g. 'static Boolean CreateSectionView(View view, Point startPoint, ..., out View sectionView)'
    """
    params = ", ".join(_param_signature(p) for p in m.GetParameters())
    if m.IsConstructor:
        return f"{type_display_name(m.DeclaringType)}({params})"
    static = "static " if m.IsStatic else ""
    return f"{static}{type_display_name(m.ReturnType)} {m.Name}({params})"


def describe_type(t: Any, member_pattern: str | None = None, include_inherited: bool = True) -> dict[str, Any]:
    """
    Constructors, methods, properties, fields and enum values of a drawing type.

    Args:
        t: A .NET Type.
        member_pattern: Optional name filter for members.
        include_inherited: Include members declared on base types.

    Returns:
        JSON-ready description.
    """
    flags = _PUBLIC_ALL if include_inherited else (_PUBLIC_ALL | BindingFlags.DeclaredOnly)

    def keep(name: str) -> bool:
        return name not in _OBJECT_MEMBERS and (member_pattern is None or wildcard_match(name, member_pattern))

    info: dict[str, Any] = {
        "name": type_display_name(t),
        "namespace": str(t.Namespace),
        "kind": type_kind(t),
        "base_type": qualified_name(t.BaseType) if t.BaseType is not None else None,
    }
    if t.IsEnum:
        info["values"] = [str(n) for n in SystemEnum.GetNames(t)]
        return info

    info["constructors"] = [method_signature(c) for c in t.GetConstructors()]
    methods = [m for m in t.GetMethods(flags) if not m.IsSpecialName and keep(str(m.Name))]
    info["methods"] = sorted({method_signature(m) for m in methods})
    props = []
    for p in t.GetProperties(flags):
        if keep(str(p.Name)) and p.GetIndexParameters().Length == 0:
            props.append({"name": str(p.Name), "type": type_display_name(p.PropertyType), "writable": bool(p.CanWrite and p.GetSetMethod() is not None)})
    info["properties"] = sorted(props, key=lambda d: d["name"])
    fields = [{"name": str(f.Name), "type": type_display_name(f.FieldType), "writable": not (f.IsInitOnly or f.IsLiteral)} for f in t.GetFields(_PUBLIC_INSTANCE) if keep(str(f.Name))]
    if fields:
        info["fields"] = sorted(fields, key=lambda d: d["name"])
    nested = [type_display_name(n) for n in t.GetNestedTypes()]
    if nested:
        info["nested_types"] = sorted(nested)
    return info


# --------------------------------------------------------------------------- handles


def object_id(obj: Any) -> int | None:
    """
    Tekla database id of a drawing object, read from its non-public Identifier.

    Same reflection the view keys use (`TeklaDrawingView.view_key`): DrawingObject
    has no public Identifier in Tekla.Structures.Drawing.

    Args:
        obj: A drawing object.

    Returns:
        The id, or None when it cannot be read.
    """
    try:
        pi = obj.GetType().GetProperty("Identifier", _NONPUBLIC_INSTANCE)
        if pi is None:
            return None
        identifier = pi.GetValue(obj, None)
        return int(identifier.ID) if identifier is not None else None
    except Exception as e:
        logger.debug("object_id failed for %s: %s", type(obj).__name__, e)
        return None


def object_handle(obj: Any) -> str | None:
    """
    Handle of a drawing object ('<TypeName>_<id>').

    Args:
        obj: A drawing object.

    Returns:
        The handle, or None when the id cannot be read.
    """
    oid = object_id(obj)
    if oid is None:
        return None
    return make_handle(str(obj.GetType().Name), oid)


def iter_drawing_objects(sheet: Any) -> list[Any]:
    """
    The sheet itself plus every object in it, views and their children included.

    Args:
        sheet: The drawing's ContainerView (`drawing.GetSheet()`).

    Returns:
        Drawing objects.
    """
    result = [sheet]
    enum = sheet.GetAllObjects()
    while enum.MoveNext():
        if enum.Current is not None:
            result.append(enum.Current)
    return result


class HandleIndex:
    """Lazily built {handle: object} map over the open drawing."""

    def __init__(self, sheet: Any):
        self._sheet = sheet
        self._index: dict[str, Any] | None = None

    def _build(self) -> dict[str, Any]:
        index: dict[str, Any] = {}
        for obj in iter_drawing_objects(self._sheet):
            handle = object_handle(obj)
            if handle is not None:
                index[handle] = obj
        return index

    def get(self, handle: str) -> Any:
        """
        Object for a handle.

        Args:
            handle: '<Type>_<id>', with or without a leading '@'.

        Returns:
            The drawing object.

        Raises:
            ValueError: If the handle is malformed or not in the open drawing.
        """
        handle = handle.lstrip("@")
        parse_handle(handle)
        if self._index is None:
            self._index = self._build()
        obj = self._index.get(handle)
        if obj is None:
            raise ValueError(f"No object with handle '{handle}' in the open drawing. Handles change when the drawing is reopened - list objects again with `get_drawing_objects`.")
        return obj

    def resolve(self, handles: Iterable[str]) -> tuple[dict[str, Any], list[str]]:
        """
        Resolve many handles at once.

        Args:
            handles: Handles to find.

        Returns:
            ({handle: object}, missing handles)
        """
        found: dict[str, Any] = {}
        missing: list[str] = []
        for h in handles:
            try:
                found[h.lstrip("@")] = self.get(h)
            except ValueError:
                missing.append(h)
        return found, missing


# --------------------------------------------------------------------------- conversion


@dataclass
class ConversionContext:
    """What JSON-to-.NET conversion may look up."""

    handles: HandleIndex | None = None
    # guid -> model Identifier; set by callers that may pass model objects
    identifier_for_guid: Callable[[str], Any] | None = None
    # '$drawing', '$sheet', ... -> live objects
    specials: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


_SYSTEM_TYPE_IENUMERABLE = None


def _ienumerable_type() -> Any:
    global _SYSTEM_TYPE_IENUMERABLE
    if _SYSTEM_TYPE_IENUMERABLE is None:
        _SYSTEM_TYPE_IENUMERABLE = SystemType.GetType("System.Collections.IEnumerable")
    return _SYSTEM_TYPE_IENUMERABLE


def _full(t: Any) -> str:
    return str(t.FullName or t.Name)


def to_net(value: Any, net_type: Any, ctx: ConversionContext | None = None) -> Any:
    """
    Convert a JSON value to the .NET type a parameter, property or field needs.

    Rules, in order: null; '@handle' -> the drawing object; primitives; enums by name
    or number; Point/Vector from {x,y,z} or [x,y,z]; PointList from a list of points;
    Identifier from a GUID string or {'guid'} / {'id'}; arrays, List<T> and ArrayList
    from lists; a string for a type with a (string) constructor = that constructor
    (attribute classes load a saved settings file this way); an object for a class
    with a parameterless constructor = new instance with its members set from the keys.

    Args:
        value: JSON value.
        net_type: Target .NET Type (by-ref types are unwrapped).
        ctx: Lookups for handles and model identifiers.

    Returns:
        A value pythonnet can pass as that type.

    Raises:
        ConversionError: If the value does not fit the type.
    """
    ctx = ctx or ConversionContext()
    if net_type.IsByRef:
        net_type = net_type.GetElementType()
    full = _full(net_type)

    if value is None:
        if net_type.IsValueType and not full.startswith("System.Nullable"):
            raise ConversionError(f"null is not allowed for {type_display_name(net_type)}")
        return None

    if isinstance(value, str) and value in ctx.specials:
        special = ctx.specials[value]
        if special is not None and not net_type.IsAssignableFrom(special.GetType()):
            raise ConversionError(f"{value} is a {special.GetType().Name}, not a {type_display_name(net_type)}")
        return special

    if not isinstance(value, (str, int, float, bool, list, dict)) and hasattr(value, "GetType"):
        # Already a .NET object (built by the caller): pass it through when it fits
        if net_type.IsAssignableFrom(value.GetType()):
            return value
        raise ConversionError(f"a {value.GetType().Name} is not a {type_display_name(net_type)}")

    if is_handle_reference(value):
        if ctx.handles is None:
            raise ConversionError("Object handles are not available here")
        obj = ctx.handles.get(value)
        if not net_type.IsAssignableFrom(obj.GetType()):
            raise ConversionError(f"{value} is a {obj.GetType().Name}, not a {type_display_name(net_type)}")
        return obj

    if full == "System.Object":
        return value
    if full == "System.String":
        if isinstance(value, (dict, list)):
            raise ConversionError("expected a string")
        return str(value)
    if full in ("System.Double", "System.Single", "System.Decimal"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConversionError(f"expected a number for {type_display_name(net_type)}")
        return float(value)
    if full in ("System.Int32", "System.Int64", "System.Int16", "System.UInt32", "System.Byte"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) != int(value):
            raise ConversionError(f"expected a whole number for {type_display_name(net_type)}")
        return int(value)
    if full == "System.Boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise ConversionError("expected true or false")

    if net_type.IsEnum:
        try:
            if isinstance(value, bool):
                raise ConversionError("expected an enum name")
            if isinstance(value, int):
                return SystemEnum.ToObject(net_type, value)
            if isinstance(value, str):
                return SystemEnum.Parse(net_type, value.replace(" ", ""), True)
        except ConversionError:
            raise
        except Exception as e:
            names = ", ".join(str(n) for n in SystemEnum.GetNames(net_type))
            raise ConversionError(f"'{value}' is not a {type_display_name(net_type)}: use one of {names}") from e
        raise ConversionError(f"expected a {type_display_name(net_type)} name")

    if full == "Tekla.Structures.Geometry3d.Point":
        if not is_point_like(value):
            raise ConversionError("expected a point {x, y, z?} or [x, y, z?]")
        return Point(*normalize_point(value))
    if full == "Tekla.Structures.Geometry3d.Vector":
        if not is_point_like(value):
            raise ConversionError("expected a vector {x, y, z?} or [x, y, z?]")
        return Vector(*normalize_point(value))
    if full == "Tekla.Structures.Drawing.PointList":
        if not isinstance(value, list) or not all(is_point_like(v) for v in value):
            raise ConversionError("expected a list of points")
        point_list = PointList()
        for v in value:
            point_list.Add(Point(*normalize_point(v)))
        return point_list
    if full == "Tekla.Structures.Identifier":
        return _to_identifier(value, ctx)
    if full == "Tekla.Structures.Geometry3d.AABB":
        if not isinstance(value, Mapping) or not is_point_like(value.get("min")) or not is_point_like(value.get("max")):
            raise ConversionError("expected a box {'min': point, 'max': point}")
        return AABB(Point(*normalize_point(value["min"])), Point(*normalize_point(value["max"])))

    if isinstance(value, list):
        return _to_net_collection(value, net_type, ctx)

    if isinstance(value, str):
        ctor = net_type.GetConstructor(SystemArray[SystemType]([SystemType.GetType("System.String")]))
        if ctor is not None and not net_type.IsAbstract:
            ctx.notes.append(f"{type_display_name(net_type)} loaded from settings file '{value}'")
            return ctor.Invoke(SystemArray[SystemObject]([value]))
        raise ConversionError(f"a string cannot become a {type_display_name(net_type)}")

    if isinstance(value, Mapping):
        if net_type.IsAbstract or net_type.IsInterface:
            raise ConversionError(f"{type_display_name(net_type)} is abstract: pass a '@handle' or a concrete value")
        ctor = net_type.GetConstructor(SystemType.EmptyTypes)
        if ctor is None:
            raise ConversionError(f"{type_display_name(net_type)} has no parameterless constructor: build it with a settings file name or `invoke_drawing_api`")
        instance = ctor.Invoke(SystemArray[SystemObject]([]))
        for key, member_value in value.items():
            set_member(instance, str(key), member_value, ctx)
        return instance

    if isinstance(value, (int, float, bool)):
        raise ConversionError(f"a {type(value).__name__} cannot become a {type_display_name(net_type)}")
    raise ConversionError(f"cannot convert {value!r} to {type_display_name(net_type)}")


def _to_identifier(value: Any, ctx: ConversionContext) -> Any:
    if isinstance(value, Mapping) and "id" in value:
        return Identifier(int(value["id"]))
    guid = value.get("guid") if isinstance(value, Mapping) else value
    if not isinstance(guid, str):
        raise ConversionError("expected a model GUID string, {'guid': ...} or {'id': ...}")
    if ctx.identifier_for_guid is None:
        raise ConversionError("Model identifiers are not available here")
    identifier = ctx.identifier_for_guid(guid)
    if identifier is None:
        raise ConversionError(f"No model object with GUID '{guid}'")
    return identifier


def _to_net_collection(value: list, net_type: Any, ctx: ConversionContext) -> Any:
    if net_type.IsArray:
        element_type = net_type.GetElementType()
        array = SystemArray.CreateInstance(element_type, len(value))
        for i, item in enumerate(value):
            array.SetValue(to_net(item, element_type, ctx), i)
        return array
    if _full(net_type) == "System.Collections.ArrayList":
        array_list = ArrayList()
        for item in value:
            array_list.Add(to_net(item, SystemType.GetType("System.Object"), ctx))
        return array_list
    if net_type.IsGenericType and len(net_type.GetGenericArguments()) == 1:
        element_type = net_type.GetGenericArguments()[0]
        concrete = net_type
        if net_type.IsInterface or net_type.IsAbstract:
            concrete = SystemType.GetType("System.Collections.Generic.List`1").MakeGenericType(SystemArray[SystemType]([element_type]))
        ctor = concrete.GetConstructor(SystemType.EmptyTypes)
        add = concrete.GetMethod("Add")
        if ctor is None or add is None:
            raise ConversionError(f"cannot build a {type_display_name(net_type)}")
        instance = ctor.Invoke(SystemArray[SystemObject]([]))
        for item in value:
            add.Invoke(instance, SystemArray[SystemObject]([to_net(item, element_type, ctx)]))
        return instance
    raise ConversionError(f"a list cannot become a {type_display_name(net_type)}")


def to_json(value: Any, depth: int = 1) -> Any:
    """
    Convert a .NET value to JSON-ready Python.

    Drawing objects become handles, points become {x, y, z}, enums their names,
    collections lists (first 50 items), other objects a dict of their public members
    while `depth` lasts, then their type name.

    Args:
        value: Any value returned by the API.
        depth: How many levels of nested objects to expand.

    Returns:
        JSON-ready value.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    try:
        t = value.GetType()
    except Exception:
        return str(value)
    full = _full(t)
    if t.IsEnum:
        return str(value)
    if full in ("Tekla.Structures.Geometry3d.Point", "Tekla.Structures.Geometry3d.Vector"):
        return {"x": round(float(value.X), 2), "y": round(float(value.Y), 2), "z": round(float(value.Z), 2)}
    if full == "Tekla.Structures.Identifier":
        return {"id": int(value.ID), "guid": str(value.GUID)}
    if full == "Tekla.Structures.Geometry3d.AABB":
        return {"min": to_json(value.MinPoint), "max": to_json(value.MaxPoint)}
    if t.IsPrimitive or full in ("System.String", "System.Decimal", "System.DateTime", "System.Guid"):
        return str(value)
    if str(t.Namespace or "").startswith(DRAWING_NAMESPACE):
        handle = object_handle(value)
        if handle is not None:
            return handle
    if _ienumerable_type().IsAssignableFrom(t):
        items: list[Any] = []
        enum = value.GetEnumerator()
        while enum.MoveNext() and len(items) < _MAX_LIST_ITEMS:
            items.append(to_json(enum.Current, depth - 1 if depth > 0 else 0))
        return items
    if depth <= 0:
        return f"<{type_display_name(t)}>"
    return dump_members(value, depth)


def dump_members(obj: Any, depth: int = 1) -> dict[str, Any]:
    """
    Public readable properties and fields of an object as JSON.

    Args:
        obj: A .NET object.
        depth: Levels of nested objects to expand.

    Returns:
        {member: value} for up to 60 members; unreadable members are skipped.
    """
    t = obj.GetType()
    out: dict[str, Any] = {}
    for p in t.GetProperties(_PUBLIC_INSTANCE):
        if len(out) >= _MAX_OBJECT_MEMBERS:
            break
        if p.GetIndexParameters().Length != 0 or not p.CanRead or str(p.Name) in out:
            continue
        try:
            out[str(p.Name)] = to_json(p.GetValue(obj, None), depth - 1)
        except Exception as e:
            logger.debug("dump_members: %s.%s unreadable: %s", t.Name, p.Name, e)
    for f in t.GetFields(_PUBLIC_INSTANCE):
        if len(out) >= _MAX_OBJECT_MEMBERS:
            break
        if str(f.Name) in out:
            continue
        try:
            out[str(f.Name)] = to_json(f.GetValue(obj), depth - 1)
        except Exception as e:
            logger.debug("dump_members: %s.%s unreadable: %s", t.Name, f.Name, e)
    return out


# --------------------------------------------------------------------------- members


def _member(t: Any, name: str) -> tuple[Any, Any]:
    """
    (PropertyInfo, None) or (None, FieldInfo) for a public instance member.

    Tekla attribute classes hide base members with `new`, which makes GetProperty
    throw AmbiguousMatchException - the most derived declaration wins.
    """
    props = [p for p in t.GetProperties(_PUBLIC_INSTANCE) if str(p.Name) == name and p.GetIndexParameters().Length == 0]
    if props:
        props.sort(key=lambda p: 0 if p.DeclaringType == t else 1)
        return props[0], None
    field_info = t.GetField(name, _PUBLIC_INSTANCE)
    if field_info is not None:
        return None, field_info
    raise ValueError(f"{type_display_name(t)} has no public member '{name}'")


def _member_type(prop: Any, field_info: Any) -> Any:
    return prop.PropertyType if prop is not None else field_info.FieldType


def _get(obj: Any, prop: Any, field_info: Any) -> Any:
    return prop.GetValue(obj, None) if prop is not None else field_info.GetValue(obj)


def _set(obj: Any, prop: Any, field_info: Any, value: Any) -> None:
    if prop is not None:
        if not prop.CanWrite or prop.GetSetMethod() is None:
            raise ValueError(f"{prop.Name} is read-only")
        prop.SetValue(obj, value, None)
    else:
        if field_info.IsInitOnly or field_info.IsLiteral:
            raise ValueError(f"{field_info.Name} is read-only")
        field_info.SetValue(obj, value)


def get_member(obj: Any, name: str) -> Any:
    """
    Read one public property or field.

    Args:
        obj: A .NET object.
        name: Member name.

    Returns:
        The member's value.
    """
    prop, field_info = _member(obj.GetType(), name)
    return _get(obj, prop, field_info)


def set_member(obj: Any, name: str, value: Any, ctx: ConversionContext | None = None) -> None:
    """
    Convert a JSON value to a member's type and assign it.

    Args:
        obj: A .NET object.
        name: Member name.
        value: JSON value.
        ctx: Conversion lookups.
    """
    prop, field_info = _member(obj.GetType(), name)
    _set(obj, prop, field_info, to_net(value, _member_type(prop, field_info), ctx))


def get_path(obj: Any, path: str) -> Any:
    """
    Read a dotted member path ('Attributes.Font.Height').

    Args:
        obj: Start object.
        path: Dotted path.

    Returns:
        The value at the end of the path.
    """
    current = obj
    for part in split_member_path(path):
        if current is None:
            raise ValueError(f"'{path}' passes through a null member before '{part}'")
        current = get_member(current, part)
    return current


def set_path(obj: Any, path: str, value: Any, ctx: ConversionContext | None = None) -> Any:
    """
    Assign a JSON value at a dotted member path, then write every parent back.

    Tekla attribute getters can hand back copies (structs, or rebuilt attribute
    objects), so after the leaf is set each owner is assigned back up the chain -
    the same reason the view wrapper does `view.Attributes = attrs` before Modify().

    Args:
        obj: Start object (a drawing object or a drawing).
        path: Dotted path, e.g. 'Attributes.Font.Height'.
        value: JSON value.
        ctx: Conversion lookups.

    Returns:
        The value read back at the path after the write.
    """
    parts = split_member_path(path)
    owners = [obj]
    for part in parts[:-1]:
        nxt = get_member(owners[-1], part)
        if nxt is None:
            raise ValueError(f"'{path}' passes through a null member '{part}'")
        owners.append(nxt)
    set_member(owners[-1], parts[-1], value, ctx)
    for i in range(len(parts) - 2, -1, -1):
        prop, field_info = _member(owners[i].GetType(), parts[i])
        try:
            _set(owners[i], prop, field_info, owners[i + 1])
        except ValueError:
            # Read-only parent: it is a reference to the live object, nothing to write back
            pass
    return get_path(obj, path)


# --------------------------------------------------------------------------- invoke


@dataclass
class InvokeResult:
    """Outcome of a reflective call."""

    signature: str
    value: Any = None
    out_values: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _plan_args(member: Any, args: Sequence[Any], ctx: ConversionContext) -> list[Any] | None:
    params = list(member.GetParameters())
    in_params = [p for p in params if not p.IsOut]
    if len(args) != len(in_params):
        return None
    converted: list[Any] = []
    it = iter(args)
    for p in params:
        if p.IsOut:
            converted.append(None)
            continue
        try:
            converted.append(to_net(next(it), p.ParameterType, ctx))
        except (ConversionError, ValueError):
            return None
    return converted


def _choose(members: Sequence[Any], args: Sequence[Any], ctx: ConversionContext, what: str) -> tuple[Any, list[Any]]:
    for m in members:
        planned = _plan_args(m, args, ctx)
        if planned is not None:
            return m, planned
    available = "\n".join(f"  {method_signature(m)}" for m in members) or "  (none)"
    raise NoMatchingOverloadError(f"No overload of {what} accepts {len(args)} argument(s) of the given shapes. Out-parameters are returned, not passed. Available:\n{available}")


def _finish(member: Any, call_args: Any, result: Any, notes: list[str]) -> InvokeResult:
    outs: dict[str, Any] = {}
    for i, p in enumerate(member.GetParameters()):
        if p.IsOut or p.ParameterType.IsByRef:
            outs[str(p.Name)] = call_args[i]
    return InvokeResult(signature=method_signature(member), value=result, out_values=outs, notes=notes)


def resolve_static(t: Any, method_name: str, args: Sequence[Any], ctx: ConversionContext | None = None) -> tuple[Any, list[Any]]:
    """
    Pick the static overload of `method_name` on `t` that fits `args`, without calling it.

    Args:
        t: Declaring .NET type.
        method_name: Method name.
        args: JSON arguments for the non-out parameters, in order.
        ctx: Conversion lookups.

    Returns:
        (MethodInfo, converted arguments)
    """
    ctx = ctx or ConversionContext()
    members = [m for m in t.GetMethods(BindingFlags.Public | BindingFlags.Static) if str(m.Name) == method_name]
    return _choose(members, args, ctx, f"{type_display_name(t)}.{method_name}")


def invoke_static(t: Any, method_name: str, args: Sequence[Any], ctx: ConversionContext | None = None) -> InvokeResult:
    """
    Call a static method, choosing the overload that fits the JSON arguments.

    Args:
        t: Declaring .NET type.
        method_name: Method name.
        args: JSON arguments for the non-out parameters, in order.
        ctx: Conversion lookups.

    Returns:
        The call's InvokeResult (out-parameters by name in `out_values`).
    """
    ctx = ctx or ConversionContext()
    member, planned = resolve_static(t, method_name, args, ctx)
    call_args = SystemArray[SystemObject](planned)
    result = member.Invoke(None, call_args)
    return _finish(member, call_args, result, ctx.notes)


def resolve_method(target: Any, method_name: str, args: Sequence[Any], ctx: ConversionContext | None = None) -> tuple[Any, list[Any]]:
    """
    Pick the instance overload of `method_name` on `target` that fits `args`, without calling it.

    Args:
        target: The object to call on.
        method_name: Method name.
        args: JSON arguments for the non-out parameters, in order.
        ctx: Conversion lookups.

    Returns:
        (MethodInfo, converted arguments)
    """
    ctx = ctx or ConversionContext()
    t = target.GetType()
    members = [m for m in t.GetMethods(_PUBLIC_INSTANCE) if str(m.Name) == method_name]
    return _choose(members, args, ctx, f"{type_display_name(t)}.{method_name}")


def invoke_method(target: Any, method_name: str, args: Sequence[Any], ctx: ConversionContext | None = None) -> InvokeResult:
    """
    Call an instance method, choosing the overload that fits the JSON arguments.

    Args:
        target: The object to call on.
        method_name: Method name.
        args: JSON arguments for the non-out parameters, in order.
        ctx: Conversion lookups.

    Returns:
        The call's InvokeResult.
    """
    ctx = ctx or ConversionContext()
    member, planned = resolve_method(target, method_name, args, ctx)
    call_args = SystemArray[SystemObject](planned)
    result = member.Invoke(target, call_args)
    return _finish(member, call_args, result, ctx.notes)


def resolve_constructor(t: Any, args: Sequence[Any], ctx: ConversionContext | None = None) -> tuple[Any, list[Any]]:
    """
    Pick the constructor of `t` that fits `args`, without calling it.

    Args:
        t: .NET type to build.
        args: JSON constructor arguments.
        ctx: Conversion lookups.

    Returns:
        (ConstructorInfo, converted arguments)
    """
    ctx = ctx or ConversionContext()
    if t.IsAbstract or t.IsInterface:
        raise ValueError(f"{type_display_name(t)} is abstract and cannot be created")
    return _choose(list(t.GetConstructors()), args, ctx, f"new {type_display_name(t)}")


def construct(t: Any, args: Sequence[Any], ctx: ConversionContext | None = None) -> InvokeResult:
    """
    Create an object, choosing the constructor that fits the JSON arguments.

    Args:
        t: .NET type to build.
        args: JSON constructor arguments.
        ctx: Conversion lookups.

    Returns:
        InvokeResult whose `value` is the new (not yet inserted) object.
    """
    ctx = ctx or ConversionContext()
    member, planned = resolve_constructor(t, args, ctx)
    call_args = SystemArray[SystemObject](planned)
    result = member.Invoke(call_args)
    return _finish(member, call_args, result, ctx.notes)


# --------------------------------------------------------------------------- geometry


def object_geometry(obj: Any) -> dict[str, Any]:
    """
    Insertion point and axis-aligned bounding box of an annotation, in view (paper) coordinates.

    Uses `InsertionPoint` where the type has one and `GetAxisAlignedBoundingBox()`
    (IAxisAlignedBoundingBox) where it is implemented. Missing parts are left out.

    Args:
        obj: A drawing object.

    Returns:
        {'insertion_point'?: {x, y, z}, 'bbox'?: [x0, y0, x1, y1]}
    """
    out: dict[str, Any] = {}
    try:
        ip = getattr(obj, "InsertionPoint", None)
        if ip is not None:
            out["insertion_point"] = to_json(ip)
    except Exception as e:
        logger.debug("InsertionPoint unreadable for %s: %s", type(obj).__name__, e)
    box = object_bbox(obj)
    if box is not None:
        out["bbox"] = [round(v, 2) for v in box]
    return out


def object_bbox(obj: Any) -> tuple[float, float, float, float] | None:
    """
    (x0, y0, x1, y1) of an object's axis-aligned bounding box, or None.

    Args:
        obj: A drawing object.

    Returns:
        The box, or None when the type has no bounding box.
    """
    try:
        method = getattr(obj, "GetAxisAlignedBoundingBox", None)
        if method is None:
            return None
        rect = method()
        lower, upper = rect.LowerLeft, rect.UpperRight
        return float(lower.X), float(lower.Y), float(upper.X), float(upper.Y)
    except Exception as e:
        logger.debug("GetAxisAlignedBoundingBox failed for %s: %s", type(obj).__name__, e)
        return None


def move_relative(obj: Any, dx: float, dy: float) -> bool:
    """
    Move an annotation by an offset in paper mm.

    Prefers IMovableRelative.MoveObjectRelative(Vector); falls back to shifting
    `InsertionPoint` and calling Modify().

    Args:
        obj: A drawing object.
        dx: Offset in X.
        dy: Offset in Y.

    Returns:
        True when the object moved.
    """
    mover = getattr(obj, "MoveObjectRelative", None)
    if mover is not None:
        try:
            if mover(Vector(dx, dy, 0.0)):
                return bool(obj.Modify())
        except Exception as e:
            logger.debug("MoveObjectRelative failed for %s: %s", type(obj).__name__, e)
    ip = getattr(obj, "InsertionPoint", None)
    if ip is None:
        return False
    obj.InsertionPoint = Point(float(ip.X) + dx, float(ip.Y) + dy, float(ip.Z))
    return bool(obj.Modify())
