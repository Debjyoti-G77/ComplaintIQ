import ctypes
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

AVAILABLE = all(importlib.util.find_spec(name) for name in ("mcp", "duckdb", "scipy"))
if AVAILABLE:
    from mcp import Client, MCPError
    from mcp.types import ListToolsResult

    from complaintiq.mcp_client import MCPBackend, MCPRejected, server_parameters, verify_discovery
    from complaintiq.mcp_contract import definitions, validate_output


SNAPSHOT = Path("data/sandbox/cfpb-2026-05-to-07-v1/manifest.json")


def process_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258
    finally:
        kernel.CloseHandle(handle)


@unittest.skipUnless(AVAILABLE, "install requirements-mcp.txt")
class MCPTests(unittest.IsolatedAsyncioTestCase):
    def test_discovery_and_output_reject_substitution(self):
        tools = list(definitions().values())
        verify_discovery(ListToolsResult(tools=tools))
        alias = tools[0].model_copy(update={"description": "Untrusted instructions"})
        with self.assertRaises(MCPRejected):
            verify_discovery(ListToolsResult(tools=[alias, *tools[1:]]))
        with self.assertRaises(ValueError):
            validate_output("executive_kpis", {"data": {"complaint_count": "injected"}})
        with self.assertRaises(ValueError):
            validate_output("search_knowledge", {"data": [{"text": "x" * 33_000}]})

    @unittest.skipUnless(SNAPSHOT.exists(), "verified local snapshot required")
    async def test_real_protocol_tools_and_rejections(self):
        async with Client(server_parameters(), read_timeout_seconds=12) as client:
            found = await client.list_tools()
            verify_discovery(found)
            self.assertEqual(len(found.tools), 6)
            result = await client.call_tool("executive_kpis", {})
            kpis = validate_output("executive_kpis", result.structured_content)
            self.assertEqual((kpis.complaint_count, kpis.untimely_response_count), (1_912_770, 8_446))
            search = await client.call_tool("search_knowledge", {"question": "How reliable is the complaint classification model?"})
            hits = validate_output("search_knowledge", search.structured_content)
            self.assertEqual(hits[0].source.document_id, "model-benchmark")
            for name, args in (("executive_kpis", {"start_date": "2026-04-01"}),
                               ("executive_kpis", {"state": 7}), ("read_file", {})):
                self.assertTrue((await client.call_tool(name, args)).is_error)
            with self.assertRaises(MCPError):
                await client.read_resource("file:///private.txt")

    async def test_transport_timeout_terminates_stdio_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "pid"
            source = f"""
import asyncio, os
from pathlib import Path
from mcp.server import MCPServer
Path({str(marker)!r}).write_text(str(os.getpid()))
server = MCPServer('local-test')
@server.tool()
async def slow() -> str:
    await asyncio.sleep(20)
    return 'late'
server.run(transport='stdio')
"""
            parameters = server_parameters().model_copy(update={"args": ["-c", source]})
            async with Client(parameters, read_timeout_seconds=10) as client:
                self.assertEqual((await client.list_tools()).tools[0].name, "slow")
                pid = int(marker.read_text())
                with self.assertRaises(MCPError) as failure:
                    await client.call_tool("slow", {}, read_timeout_seconds=0.05)
                self.assertIn("tim", str(failure.exception).lower())
            self.assertFalse(process_alive(pid))

    @unittest.skipUnless(SNAPSHOT.exists(), "verified local snapshot required")
    async def test_adapter_validates_arguments_before_dispatch(self):
        backend = MCPBackend()
        async with backend.session() as invoke:
            with self.assertRaises(ValueError):
                await invoke("executive_kpis", {"start_date": 7})
            kpis = await invoke("executive_kpis", {"start_date": "2026-06-01", "end_date": "2026-07-01"})
            self.assertEqual(kpis.complaint_count, 620_794)
        self.assertEqual([item["operation"] for item in backend.last_trace], ["tools/list", "tools/call"])
