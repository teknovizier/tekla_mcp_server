"""
Full drawing API escape hatch: call any Tekla.Structures.Drawing* member, or run a C# drawing script.

Off by default. Both tools carry the `drawing_api_unsafe` tag, which the server disables
unless `settings.json` has `"drawing_api": {"enabled": true}`. Neither is read-only, so
read-only mode refuses them too. Use `describe_drawing_api` (always available) to find
what to call.
"""

from pathlib import Path
from typing import Annotated, Any

from fastmcp.server.providers import LocalProvider
from fastmcp.tools import ToolResult
from pydantic import Field

from tekla_mcp_server.config import get_advanced_option_directories, get_config
from tekla_mcp_server.drawing_layout import check_script_source, validate_script_name
from tekla_mcp_server.init import logger
from tekla_mcp_server.providers.operations_provider import run_macro
from tekla_mcp_server.tekla.drawing_api import (
    ConversionContext,
    find_type,
    invoke_method,
    invoke_static,
    method_signature,
    construct,
    resolve_constructor,
    resolve_method,
    resolve_static,
    to_json,
)
from tekla_mcp_server.tekla.drawing_session import DrawingSession
from tekla_mcp_server.tekla.utils import wait_for_macro
from tekla_mcp_server.utils import mcp_handler

drawing_api_provider = LocalProvider()

UNSAFE_TAG = "drawing_api_unsafe"
SCRIPT_PREFIX = "MCPScript_"


def _session_or_none() -> DrawingSession | None:
    try:
        return DrawingSession()
    except RuntimeError:
        return None


@drawing_api_provider.tool(tags={"drawings", UNSAFE_TAG}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def invoke_drawing_api(
    target: Annotated[
        str,
        Field(description="'static:<Type>' for a static method, 'new:<Type>' for a constructor, '@<handle>' for an object, '#<view_key>' for a view, '$drawing' or '$sheet'"),
    ],
    method: Annotated[str | None, Field(description="Method name (not used with 'new:')")] = None,
    args: Annotated[list[Any], Field(description="Arguments in order, without out-parameters. Same conventions as `insert_drawing_object`")] = [],
    insert: Annotated[bool, Field(description="With 'new:', Insert() the created object")] = False,
    modify: Annotated[bool, Field(description="After an instance call, Modify() the target")] = False,
    dry_run: Annotated[bool, Field(description="Only report which overload the arguments pick")] = False,
) -> ToolResult:
    """
    Call any public method or constructor of the Tekla.Structures.Drawing namespaces.

    The overload is chosen from the argument shapes; when none fits, the error lists them all.
    Returned objects come back as handles, out-parameters by name. Changes to the open drawing are committed.

    ## EXAMPLES
    # Merge two marks
    {"target": "static:Tekla.Structures.Drawing.Operations.Operation", "method": "MergeMarks", "args": [["@Mark_101", "@Mark_102"]]}
    # Read a view's display coordinate system
    {"target": "#FrontView_77", "method": "get_DisplayCoordinateSystem"}
    """
    session = _session_or_none()
    ctx = session.ctx if session is not None else ConversionContext()
    args = [session.view(a[1:]).view if session is not None and isinstance(a, str) and a.startswith("#") else a for a in args]

    if target.startswith("static:") or target.startswith("new:"):
        kind, type_name = target.split(":", 1)
        t = find_type(type_name)
        if kind == "new":
            if dry_run:
                return ToolResult(structured_content={"status": "success", "dry_run": True, "signature": method_signature(resolve_constructor(t, args, ctx)[0])})
            result = construct(t, args, ctx)
            if insert and not result.value.Insert():
                raise RuntimeError(f"Insert() failed ({result.signature}).")
        else:
            if not method:
                raise ValueError("method is required with 'static:'")
            if dry_run:
                return ToolResult(structured_content={"status": "success", "dry_run": True, "signature": method_signature(resolve_static(t, method, args, ctx)[0])})
            result = invoke_static(t, method, args, ctx)
    else:
        if session is None:
            raise RuntimeError("No drawing is open: object targets need an open drawing.")
        if not method:
            raise ValueError("method is required for an object target")
        if target.startswith("#"):
            obj = session.view(target[1:]).view
        elif target in ctx.specials:
            obj = ctx.specials[target]
        else:
            obj = session.handles.get(target)
        if dry_run:
            return ToolResult(structured_content={"status": "success", "dry_run": True, "signature": method_signature(resolve_method(obj, method, args, ctx)[0])})
        result = invoke_method(obj, method, args, ctx)
        if modify and not obj.Modify():
            raise RuntimeError("Modify() returned false on the target.")

    if session is not None:
        session.drawing.commit_changes()
    logger.info("invoke_drawing_api: %s", result.signature)
    return ToolResult(
        structured_content={
            "status": "success",
            "signature": result.signature,
            "result": to_json(result.value, depth=1),
            "out": {k: to_json(v, depth=1) for k, v in result.out_values.items()},
            "notes": result.notes,
        }
    )


def _script_path(file_name: str) -> Path:
    directories = get_advanced_option_directories("XS_MACRO_DIRECTORY")
    if not directories:
        raise FileNotFoundError("XS_MACRO_DIRECTORY is not configured or has no valid directories.")
    return Path(directories[0]) / "drawings" / file_name


@drawing_api_provider.tool(tags={"drawings", UNSAFE_TAG}, annotations={"readOnlyHint": False, "destructiveHint": True})
@mcp_handler(scope="tool")
def run_drawing_script(
    name: Annotated[str, Field(description="Script name: letters, digits, underscores")],
    code: Annotated[str, Field(description="C# Tekla macro: 'namespace Tekla.Technology.Akit.UserScript { public class Script { public static void Run(IScript akit) { ... } } }'")],
    confirm: Annotated[bool, Field(description="false = check and show the script only; true = write it and run it in Tekla")] = False,
) -> ToolResult:
    """
    Run a short C# drawing macro for multi-step jobs no tool covers.

    The script is refused if it uses the file system, processes, the network, the registry,
    native code or dynamic assembly loading. Without `confirm: true` it is only checked and
    returned, so the user can read it first. Saved as drawings/MCPScript_<name>.cs in XS_MACRO_DIRECTORY.
    """
    file_name = validate_script_name(SCRIPT_PREFIX + name)
    problems = check_script_source(code, get_config().drawing_script_max_chars)
    if problems:
        return ToolResult(structured_content={"status": "error", "message": "Script refused", "problems": problems})
    path = _script_path(file_name)
    if not confirm:
        return ToolResult(
            structured_content={"status": "success", "dry_run": True, "would_write": str(path), "code": code, "message": "Show the script to the user; call again with confirm: true to run it."}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    macro_name = f"..\\drawings\\{file_name}"
    result = run_macro(macro_name=macro_name)
    if result.structured_content.get("status") != "success":
        raise RuntimeError(f"Tekla did not start {macro_name}. Check that a drawing is open and the script compiles.")
    wait_for_macro(macro_name)
    return ToolResult(structured_content={"status": "success", "macro": macro_name, "path": str(path)})
