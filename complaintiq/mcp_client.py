"""ComplaintIQ MCP client adapter. The only target is our local STDIO module."""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter

from mcp import Client, StdioServerParameters

from .assistant_tools import validate_arguments
from .mcp_contract import MCP_ARGS, definitions, validate_output
from .serving_analytics import Channel, Dimension, Product, State


class MCPRejected(RuntimeError):
    pass


def server_parameters():
    env = {key: os.environ[key] for key in ("COMPLAINTIQ_SNAPSHOT_MANIFEST", "PYTHONPATH") if key in os.environ}
    if "COMPLAINTIQ_SNAPSHOT_MANIFEST" in env:
        env["COMPLAINTIQ_SNAPSHOT_MANIFEST"] = str(Path(env["COMPLAINTIQ_SNAPSHOT_MANIFEST"]).resolve())
    env.update(OTEL_SDK_DISABLED="true", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONNOUSERSITE="1")
    return StdioServerParameters(command=sys.executable, args=["-m", "complaintiq.mcp_server"], env=env,
                                 cwd=Path(__file__).resolve().parents[1], encoding_error_handler="strict")


def verify_discovery(result):
    actual = {tool.name: tool for tool in result.tools}
    expected = definitions()
    if result.next_cursor or len(actual) != len(result.tools) or actual != expected:
        raise MCPRejected("Unexpected MCP tool discovery contract")


class MCPBackend:
    def __init__(self):
        self.last_trace = []

    @asynccontextmanager
    async def session(self):
        self.last_trace = []
        start = perf_counter()
        async with asyncio.timeout(15):
            async with Client(server_parameters(), read_timeout_seconds=6, middleware=[], cache=None) as client:
                discovered = await client.list_tools()
                verify_discovery(discovered)
                self.last_trace.append({"operation": "tools/list", "ms": (perf_counter() - start) * 1000})

                async def invoke(name, arguments):
                    if name not in MCP_ARGS:
                        raise MCPRejected("Unknown MCP tool")
                    validated = validate_arguments(MCP_ARGS[name], arguments)
                    began = perf_counter()
                    async with asyncio.timeout(5):
                        result = await client.call_tool(name, validated.model_dump(mode="json", exclude_none=True))
                    if result.is_error or result.structured_content is None:
                        raise MCPRejected("MCP tool failed")
                    output = validate_output(name, result.structured_content)
                    if name in {"distributions", "response_performance"}:
                        codes = {Dimension.product: Product, Dimension.state: State,
                                 Dimension.submission_channel: Channel}[validated.dimension]
                        valid = {code.value for code in codes} - {"MISSING"}
                        if validated.dimension != Dimension.product:
                            valid.add(None)
                        if len(output) > validated.limit or any(row.category not in valid for row in output):
                            raise MCPRejected("Unexpected MCP categories or result limit")
                    self.last_trace.append({"operation": "tools/call", "tool": name, "ms": (perf_counter() - began) * 1000})
                    return output

                yield invoke
