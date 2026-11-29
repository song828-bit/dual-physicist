"""Explicit, billable smoke test: one metadata lookup and three small generations."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_mcp import DEFAULT_TIER, load_model_routes, make_client


async def verify(project, model, thinking):
    marker = "LATTICE-" + secrets.token_hex(6).upper()
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve().parents[1] / "gemini_mcp.py")],
        env={"GEMINI_API_KEY": os.environ["GEMINI_API_KEY"]},
    )
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=1810)) as client:
            await client.initialize()
            tools = await client.list_tools()
            assert [tool.name for tool in tools.tools] == ["gemini_collaborate"]

            async def ask(message, **kwargs):
                response = await client.call_tool("gemini_collaborate", {
                    "project_dir": str(project), "message": message, "model": model,
                    "search": "off", "thinking": thinking, "max_output_tokens": 512, **kwargs,
                })
                if response.isError:
                    raise RuntimeError("The MCP tool returned a protocol error.")
                data = response.structuredContent or json.loads(response.content[0].text)
                if data["status"] != "completed":
                    raise RuntimeError(data["error"])
                return data

            first_message = (
                f"For this synthetic test the verification marker is {marker}. "
                "Remember it for the next turn. Give the derivative of x squared in Markdown "
                "with a LaTeX formula enclosed by dollar signs."
            )
            first = await ask(first_message, context_policy="new")
            assert ("$" in first["answer"] or r"\(" in first["answer"]) and "2x" in first["answer"]
            follow_up = (
                "What verification marker did I supply earlier in this same conversation? "
                "Return only the exact marker if available, otherwise reply ABSENT."
            )
            second = await ask(follow_up, context_policy="continue", session_id=first["session_id"])
            assert marker in second["answer"]
            assert second["previous_interaction_id"] == first["interaction_id"]
            fresh = await ask(follow_up, context_policy="fresh", session_id=first["session_id"])
            assert "ABSENT" in fresh["answer"].upper() and marker not in fresh["answer"]
            assert fresh["session_id"] != first["session_id"] and fresh["previous_interaction_id"] is None

            original = json.loads(Path(first["metadata_path"]).read_bytes())
            separate = json.loads(Path(fresh["metadata_path"]).read_bytes())
            assert len(original["turns"]) == 2 and len(separate["turns"]) == 1
            assert original["interaction_id"] == second["interaction_id"]
            assert original["turns"][0]["message"] == first_message
            for result in (first, second, fresh):
                discussion = Path(result["discussion_path"]).read_text(encoding="utf-8")
                assert result["message"] in discussion and result["answer"] in discussion
                assert result["usage"].get("total_tokens", 0) > 0
            print(json.dumps({
                "project_dir": str(project), "model": model,
                "usage": [result["usage"] for result in (first, second, fresh)],
                "markdown_and_latex": True, "continue": True, "fresh": True, "records": True,
            }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-live", action="store_true", help="Allow three real generation calls.")
    args = parser.parse_args()
    if not args.run_live:
        parser.error("Specify --run-live to allow billable generation.")
    tiers, levels, _ = load_model_routes()
    route = tiers[DEFAULT_TIER]
    model = route["model"]
    thinking = "low" if "low" in levels[model] else route["thinking"]
    print(f"Checking model metadata for {model}.", flush=True)
    try:
        with make_client() as client:
            metadata = client.models.get(model=model)
    except Exception as exc:
        status = getattr(exc, "code", None)
        raise SystemExit(f"Model metadata lookup failed ({type(exc).__name__}, HTTP {status}).") from None
    if metadata.name != f"models/{model}":
        raise SystemExit("Google returned different model metadata. No generation attempted.")
    print("Model metadata confirmed.", flush=True)
    project = Path(tempfile.mkdtemp(prefix="dual-physicist-smoke-")).resolve()
    print(f"Smoke records: {project}", flush=True)
    asyncio.run(verify(project, model, thinking))
