"""
Pure helpers for the drawing object tools: handles, points, overlap solving, script checks.

Nothing here touches Tekla, so every function is unit-tested in CI. The Tekla-side
counterparts live in `tekla/drawing_api.py`.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping, Sequence
from typing import Any

# A drawing object handle is "<TypeName>_<database id>", e.g. "Text_48211".
# The id is Tekla's non-public Identifier.ID - valid while the drawing stays open.
_HANDLE_RE = re.compile(r"^(?P<type>[A-Za-z][A-Za-z0-9]*)_(?P<id>-?\d+)$")

Box = tuple[float, float, float, float]


def make_handle(type_name: str, object_id: int) -> str:
    """
    Build a drawing object handle.

    Args:
        type_name: .NET type name of the object (e.g. 'Text', 'Mark').
        object_id: Tekla database id of the object.

    Returns:
        The handle string, e.g. 'Text_48211'.
    """
    return f"{type_name}_{int(object_id)}"


def parse_handle(handle: str) -> tuple[str, int]:
    """
    Split a handle into its type name and database id.

    Args:
        handle: A handle from `make_handle`.

    Returns:
        (type_name, object_id)

    Raises:
        ValueError: If the handle is malformed.
    """
    match = _HANDLE_RE.match(handle.strip())
    if match is None:
        raise ValueError(f"Invalid drawing object handle '{handle}'. Expected '<Type>_<id>', e.g. 'Text_48211' (from `get_drawing_objects`).")
    return match.group("type"), int(match.group("id"))


def is_handle_reference(value: Any) -> bool:
    """
    True when a JSON argument refers to a drawing object by handle ('@Text_48211').

    Args:
        value: Any JSON value.

    Returns:
        True for a string starting with '@' followed by a valid handle.
    """
    if not isinstance(value, str) or not value.startswith("@"):
        return False
    try:
        parse_handle(value[1:])
    except ValueError:
        return False
    return True


def wildcard_match(name: str, pattern: str) -> bool:
    """
    Case-insensitive shell-style match ('*Dimension*Attributes').

    Args:
        name: Name to test.
        pattern: Pattern, '*' and '?' are wildcards. No wildcard = substring match.

    Returns:
        True on match.
    """
    name_l, pattern_l = name.lower(), pattern.lower()
    if not any(c in pattern_l for c in "*?["):
        return pattern_l in name_l
    return fnmatch.fnmatchcase(name_l, pattern_l)


def normalize_point(value: Any) -> tuple[float, float, float]:
    """
    Accept a point as {"x":..,"y":..,"z"?:..} or [x, y(, z)].

    Args:
        value: JSON point.

    Returns:
        (x, y, z) with z defaulting to 0.

    Raises:
        ValueError: If the value is not a point.
    """
    if isinstance(value, Mapping):
        if "x" not in value or "y" not in value:
            raise ValueError(f"Point needs 'x' and 'y': {value}")
        return float(value["x"]), float(value["y"]), float(value.get("z", 0.0))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) in (2, 3):
        x, y = float(value[0]), float(value[1])
        z = float(value[2]) if len(value) == 3 else 0.0
        return x, y, z
    raise ValueError(f"Not a point: {value!r}. Use {{'x': 0, 'y': 0}} or [x, y].")


def is_point_like(value: Any) -> bool:
    """
    True when `normalize_point` would accept the value.

    Args:
        value: Any JSON value.

    Returns:
        True for a point-shaped value.
    """
    try:
        normalize_point(value)
    except (ValueError, TypeError):
        return False
    return True


def split_member_path(path: str) -> list[str]:
    """
    Split a dotted member path ('Attributes.Font.Height') into its parts.

    Args:
        path: Dotted path of public properties or fields.

    Returns:
        The path segments.

    Raises:
        ValueError: If the path is empty or has an empty or non-identifier segment.
    """
    parts = [p.strip() for p in path.split(".")]
    if not path.strip() or any(not p.isidentifier() for p in parts):
        raise ValueError(f"Invalid member path '{path}'. Use dotted property names, e.g. 'Attributes.Font.Height'.")
    return parts


def boxes_overlap(a: Box, b: Box, gap: float = 0.0) -> bool:
    """
    True when two axis-aligned boxes (x0, y0, x1, y1) overlap or come closer than `gap`.

    Args:
        a: First box.
        b: Second box.
        gap: Required clear distance.

    Returns:
        True on overlap.
    """
    return a[0] < b[2] + gap and b[0] < a[2] + gap and a[1] < b[3] + gap and b[1] < a[3] + gap


def _shift(box: Box, dx: float, dy: float) -> Box:
    return box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy


def resolve_overlaps(
    movable: Mapping[str, Box],
    fixed: Sequence[Box] = (),
    gap: float = 1.0,
    step: float = 2.0,
    max_shift: float = 40.0,
) -> dict[str, tuple[float, float]]:
    """
    Find small moves that clear overlaps between movable boxes (marks) and fixed ones.

    Greedy and deterministic: boxes are placed in key order; each box that collides
    with an already placed or fixed box tries offsets on growing rings (up, down,
    right, left, then diagonals) until it is clear or `max_shift` is reached.
    Boxes that cannot be cleared stay where they are.

    Args:
        movable: Boxes that may move, keyed by handle.
        fixed: Boxes that must not be covered (part outlines, other annotations).
        gap: Clear distance to keep, in paper mm.
        step: Ring spacing, in paper mm.
        max_shift: Largest move to try, in paper mm.

    Returns:
        {key: (dx, dy)} for every movable box that needs to move. Boxes that are
        already clear, or could not be cleared, are omitted.
    """
    if step <= 0:
        raise ValueError("step must be positive")
    placed: list[Box] = list(fixed)
    moves: dict[str, tuple[float, float]] = {}
    directions = [(0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)]

    for key in sorted(movable):
        box = movable[key]
        if not any(boxes_overlap(box, other, gap) for other in placed):
            placed.append(box)
            continue
        found: tuple[float, float] | None = None
        ring = step
        while ring <= max_shift + 1e-9 and found is None:
            for ux, uy in directions:
                dx, dy = ux * ring, uy * ring
                candidate = _shift(box, dx, dy)
                if not any(boxes_overlap(candidate, other, gap) for other in placed):
                    found = (dx, dy)
                    break
            ring += step
        if found is None:
            placed.append(box)
            continue
        moves[key] = found
        placed.append(_shift(box, *found))
    return moves


# Namespaces and calls a drawing script must not use. The script runs inside Tekla with
# the user's rights, so anything that reaches the file system, processes, the network,
# the registry or dynamic code loading is refused before the file is written.
_SCRIPT_FORBIDDEN = (
    (r"\bSystem\.IO\b", "System.IO (file system access)"),
    (r"\bSystem\.Diagnostics\b", "System.Diagnostics (processes)"),
    (r"\bProcess\b", "Process"),
    (r"\bSystem\.Net\b", "System.Net (network)"),
    (r"\bHttpClient\b|\bWebClient\b|\bWebRequest\b", "HTTP clients"),
    (r"\bMicrosoft\.Win32\b|\bRegistry\b", "the registry"),
    (r"\bSystem\.Reflection\.Emit\b|\bAssembly\.Load", "dynamic assembly loading"),
    (r"\bDllImport\b|\bextern\b", "native code"),
    (r"\bEnvironment\.Exit\b", "Environment.Exit"),
    (r"\bFile\.|\bDirectory\.", "File/Directory calls"),
)


def check_script_source(code: str, max_chars: int) -> list[str]:
    """
    List the reasons a drawing script must not run.

    Args:
        code: C# macro source.
        max_chars: Largest allowed script.

    Returns:
        Problems found, empty when the script may run.
    """
    problems: list[str] = []
    if not code.strip():
        problems.append("Script is empty.")
    if len(code) > max_chars:
        problems.append(f"Script is {len(code)} characters, the limit is {max_chars}.")
    for pattern, label in _SCRIPT_FORBIDDEN:
        if re.search(pattern, code):
            problems.append(f"Uses {label}, which drawing scripts may not use.")
    if "Tekla.Technology.Akit.UserScript" not in code:
        problems.append("Not a Tekla macro: it must declare 'namespace Tekla.Technology.Akit.UserScript' with a 'public static void Run(IScript akit)'.")
    return problems


_SCRIPT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,60}$")


def validate_script_name(name: str) -> str:
    """
    Validate a script name and return its file name.

    Args:
        name: Script name without extension.

    Returns:
        '<name>.cs'

    Raises:
        ValueError: If the name has anything but letters, digits and underscores.
    """
    if not _SCRIPT_NAME_RE.match(name):
        raise ValueError("Script name must start with a letter and use only letters, digits and underscores (max 61 characters).")
    return f"{name}.cs"
