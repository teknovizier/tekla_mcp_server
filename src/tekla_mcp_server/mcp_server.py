"""
MCP Server for Tekla

This server facilitates interaction with Tekla Structures, allowing users to
speed-up modeling processes.
"""

from fastmcp import FastMCP
from fastmcp.server.transforms import ResourcesAsTools, Transform
import argparse

#import sys
#import os
# TODO: This is needed when PYTHONPATH can not be set due to environment restrictions or agent limitations
# When this is the case, uncomment the following line to manually add the parent directory to sys.path
# Otherwise, run the server as follows from the project root as follows:
# set PYTHONPATH=src
# python src/tekla_mcp_server/mcp_server.py
# OR
# cd src
# python -m tekla_mcp_server.mcp_server
#sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from tekla_mcp_server.config import get_config
from tekla_mcp_server.init import logger
from tekla_mcp_server.providers import (
    resources_provider,
    selection_provider,
    view_provider,
    properties_provider,
    operations_provider,
    components_provider,
    drawings_provider,
    modeling_provider,
    drawing_objects_provider,
    annotations_provider,
    drawing_authoring_provider,
    drawing_api_provider,
)


class ReadOnlyToolFilter(Transform):
    """Allows only tools marked as read-only, hiding them from the listing and refusing direct calls.

    A tool with no annotations (or readOnlyHint unset) is hidden, so a
    tool that someone forgets to annotate never silently leaks into read-only mode.
    """

    async def list_tools(self, tools):
        """
        Keep only tools annotated as read-only.

        Args:
            tools: Tools to filter

        Returns:
            Read-only tools
        """
        return [t for t in tools if t.annotations and t.annotations.read_only_hint]

    async def get_tool(self, name, call_next, *, version=None):
        """
        Refuse tools that are not read-only when they are called by name.

        Args:
            name: Requested tool name
            call_next: Resolver of the next transform
            version: Optional version filter

        Returns:
            The tool if it is read-only, None otherwise
        """
        tool = await call_next(name, version=version)
        if tool is None or not (tool.annotations and tool.annotations.read_only_hint):
            return None
        return tool


mcp = FastMCP("Tekla MCP Server")


# Add all providers to the MCP server
mcp.add_provider(resources_provider)

mcp.add_provider(selection_provider)
mcp.add_provider(view_provider)
mcp.add_provider(properties_provider)
mcp.add_provider(operations_provider)
mcp.add_provider(components_provider)
mcp.add_provider(drawings_provider)
mcp.add_provider(modeling_provider)
mcp.add_provider(drawing_objects_provider)
mcp.add_provider(annotations_provider)
mcp.add_provider(drawing_authoring_provider)
mcp.add_provider(drawing_api_provider)


# Run the MCP server locally
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the Tekla MCP Server")
    parser.add_argument("--transport", type=str, choices=["http", "stdio", "streamable-http", "sse"], default="stdio", help="Transport protocol to use (default: stdio)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to run the server on")
    parser.add_argument("--port", type=int, default=9000, help="Port to run the server on")
    args = parser.parse_args()

    from tekla_mcp_server.embeddings import is_embeddings_enabled, check_embeddings_ready

    if not is_embeddings_enabled():
        logger.info("Embeddings are disabled")
    else:
        try:
            if check_embeddings_ready():
                from tekla_mcp_server.tekla.template_attrs_parser import TemplateAttributeParser

                logger.info("Pre-loading embeddings at startup...")
                TemplateAttributeParser.preload()
                logger.info("Embeddings ready")
        except (ImportError, ValueError) as e:
            logger.warning("Embeddings validation failed: %s. Continuing without embeddings", e)

    if get_config().read_only:
        mcp.add_transform(ReadOnlyToolFilter())
        logger.info("Read-only mode: only read-only tools shown")

    disabled = set(get_config().excluded_tags)
    if not get_config().drawing_api_enabled:
        # invoke_drawing_api / run_drawing_script stay off unless settings.json turns them on
        disabled.add("drawing_api_unsafe")
    if disabled:
        mcp.disable(tags=disabled)
        logger.info("Disabled tools with tags: %s", disabled)

    mcp.add_transform(ResourcesAsTools(mcp))

    if args.transport == "stdio":
        mcp.run(transport=args.transport)
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)
