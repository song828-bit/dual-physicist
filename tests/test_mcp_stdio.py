import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]


class MCPStdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_starts_and_discovers_the_collaboration_tool(self):
        server = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "gemini_mcp.py")],
            cwd=ROOT,
            env={"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""},
        )
        async with asyncio.timeout(20):
            async with stdio_client(server) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = (await client.list_tools()).tools
                    self.assertEqual([tool.name for tool in tools], ["gemini_collaborate"])
                    schema = tools[0].inputSchema
                    self.assertIn("message", schema["required"])
                    self.assertIn("project_dir", schema["required"])
                    self.assertTrue(
                        {"session_id", "context_policy", "file_paths", "search", "mode", "model", "thinking"}
                        <= schema["properties"].keys()
                    )
                    self.assertEqual(schema["properties"]["search"]["default"], "on")
                    missing_fields = await client.call_tool("gemini_collaborate", {})
                    self.assertTrue(missing_fields.isError)
                    invalid_policy = await client.call_tool(
                        "gemini_collaborate",
                        {"message": "offline", "project_dir": str(ROOT), "context_policy": "typo"},
                    )
                    self.assertTrue(invalid_policy.isError)

    async def test_mcp_result_contains_latex_and_persisted_turn_metadata(self):
        fixture = dedent(r"""
            from contextlib import nullcontext
            from types import SimpleNamespace

            from google.genai import interactions
            import gemini_mcp

            class OfflineInteractions:
                def create(self, **request):
                    assert request["input"] == "Offline MCP round trip"
                    assert request["store"] and not request.get("previous_interaction_id")
                    route = gemini_mcp.load_model_routes()[0]["economy"]
                    assert request["model"] == route["model"]
                    assert request["generation_config"]["thinking_level"] == route["thinking"]
                    assert request["generation_config"]["max_output_tokens"] == 32768
                    assert request["tools"] == [{"type": "google_search"}]
                    return interactions.Interaction(
                        id="offline-stdio",
                        status="completed",
                        steps=[interactions.ModelOutputStep(content=[
                            interactions.TextContent(text=r"MCP response $\psi(x)=x$.")
                        ])],
                        usage=interactions.Usage(total_tokens=12),
                    )

            gemini_mcp.make_client = lambda: nullcontext(SimpleNamespace(interactions=OfflineInteractions()))
            gemini_mcp.mcp.run(transport="stdio")
        """)
        server = StdioServerParameters(
            command=sys.executable,
            args=["-c", fixture],
            cwd=ROOT,
            env={"GEMINI_API_KEY": "offline-placeholder", "GOOGLE_API_KEY": "", "GEMINI_THINKING": ""},
        )
        with TemporaryDirectory() as project:
            async with asyncio.timeout(20):
                async with stdio_client(server) as (read, write):
                    async with ClientSession(read, write) as client:
                        await client.initialize()
                        result = await client.call_tool(
                            "gemini_collaborate",
                            {
                                "message": "Offline MCP round trip",
                                "project_dir": project,
                                "session_id": "mcp",
                                "model": "economy",
                            },
                        )
            self.assertFalse(result.isError, result.content)
            data = result.structuredContent
            if data is None:
                self.assertEqual(len(result.content), 1)
                self.assertEqual(result.content[0].type, "text")
                data = json.loads(result.content[0].text)
            self.assertEqual(data["status"], "completed")
            self.assertEqual(data["interaction_id"], "offline-stdio")
            self.assertEqual(data["answer"], r"MCP response $\psi(x)=x$.")
            self.assertEqual(data["usage"]["total_tokens"], 12)
            self.assertEqual(data["parameters"]["model_alias"], "economy")
            metadata = json.loads(Path(data["metadata_path"]).read_text(encoding="utf-8"))
            self.assertEqual(metadata["turns"][0]["answer"], data["answer"])


if __name__ == "__main__":
    unittest.main()
