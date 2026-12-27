"""Standalone read-only ComplaintIQ MCP subprocess. STDIO is the only transport."""

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from anyio import to_thread
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ListToolsResult, TextContent

from .assistant_knowledge import Knowledge
from .assistant_tools import analytics_result, validate_arguments
from .mcp_contract import MCP_ARGS, OUTPUTS, KnowledgeHit, bounded_json, definitions
from .serving_analytics import Analytics

ROOT = Path(__file__).resolve().parents[1]


def create_server(manifest: Path, *, analytics_loader=None):
    tools = definitions()

    @asynccontextmanager
    async def lifespan(_server):
        loader = analytics_loader or (lambda: Analytics.open(manifest))
        analytics = await to_thread.run_sync(loader)
        try:
            yield analytics, Knowledge()
        finally:
            analytics.close()

    async def list_tools(_ctx, _params):
        return ListToolsResult(tools=list(tools.values()))

    def error(message):
        return CallToolResult(is_error=True, content=[TextContent(type="text", text=message)])

    async def call_tool(ctx, params):
        name = params.name
        if name not in tools:
            return error("Unknown ComplaintIQ tool")
        try:
            arguments = validate_arguments(MCP_ARGS[name], params.arguments if params.arguments is not None else {})
        except (TypeError, ValueError):
            return error("Invalid ComplaintIQ tool arguments")
        analytics, knowledge = ctx.lifespan_context
        try:
            if name == "search_knowledge":
                matches = knowledge.retrieve(arguments.question)
                result = [KnowledgeHit(source=chunk.source(), text=chunk.text, relevance=score) for chunk, score in matches]
            else:
                result = await to_thread.run_sync(analytics_result, analytics, name, arguments)
            payload = {"data": OUTPUTS[name].dump_python(result, mode="json")}
            text = bounded_json(payload).decode()
            return CallToolResult(structured_content=payload, content=[TextContent(type="text", text=text)])
        except Exception:
            return error("Local ComplaintIQ tool failed")

    server = Server("complaintiq", version="1.0.0", lifespan=lifespan, on_list_tools=list_tools, on_call_tool=call_tool)
    server.middleware.clear()
    return server


async def serve(server=None):
    manifest = Path(os.getenv("COMPLAINTIQ_SNAPSHOT_MANIFEST", str(ROOT / "data/sandbox/cfpb-2026-05-to-07-v1/manifest.json")))
    server = server or create_server(manifest)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main():
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return
    except Exception:
        print("ComplaintIQ MCP server stopped after a local startup or transport error.", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
