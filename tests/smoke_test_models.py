"""Check the deployed Dual-Physicist MCP locally, or run paid probes with --live."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
from time import perf_counter
import tomllib

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gemini_mcp import DEFAULT_TIER, clean, load_model_routes


LATEX_PROMPT = (
    "请只用一个 Markdown LaTeX 公式写出位置算符与动量算符的正则对易关系。"
    "使用 x 和 p 标识两个算符，不加解释。"
)
RECALL_PROMPT = "What verification marker did I supply earlier in this conversation? Return only the exact marker."
ABSENCE_PROMPT = (
    "Reply MARKER: ABSENT if this conversation has no earlier verification marker. "
    "Only give the marker if it was supplied earlier in this conversation."
)
SEARCH_PROMPT = (
    "Use Google Search to check the current official Google Gemini Developer API pricing page. "
    "Give the current standard paid input and output rates of Gemini 4 Carbon "
    "in USD per million tokens with an official source. Keep it to one sentence."
)
CONTINUOUS_TIERS = {"research", "deep"}


def config_path():
    return Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def get_server(path, live):
    config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    entry = config["mcp_servers"]["gemini_collaboration"]
    if not entry.get("enabled", True):
        raise ValueError("gemini_collaboration is disabled in Codex config.")
    env = {name: os.environ[name] for name in entry.get("env_vars", []) if name in os.environ}
    env.update(entry.get("env", {}))
    key_present = bool(env.get("GEMINI_API_KEY"))
    if live and not key_present:
        raise ValueError("The deployed MCP process cannot receive GEMINI_API_KEY from this environment.")
    setup = {
        "codex_config": str(path),
        "mcp_command": entry["command"],
        "gemini_api_key_present": key_present,
        "gemini_api_key_source": ("config.env" if "GEMINI_API_KEY" in entry.get("env", {})
                                   else "inherited GEMINI_API_KEY via config.env_vars"),
        "forwarded_variable_names": entry.get("env_vars", []),
        "sdk": version("google-genai"),
        "mcp_sdk": version("mcp"),
        "configured_default_model": env.get("GEMINI_MODEL") or DEFAULT_TIER,
        "configured_thinking_override": env.get("GEMINI_THINKING") or None,
        "configured_tool_timeout_sec": entry.get("tool_timeout_sec", 600),
    }
    if not live:
        env.update(GEMINI_API_KEY="", GOOGLE_API_KEY="")
    return StdioServerParameters(command=entry["command"], args=entry.get("args", []),
                                 cwd=entry.get("cwd"), env=env), clean(setup)


def select_models(tiers, levels, selectors, effective_default, thinking_override):
    chosen = selectors or list(tiers)
    if not selectors:
        chosen += [model for model in levels if model not in {route["model"] for route in tiers.values()}]
        if effective_default not in tiers and effective_default not in chosen:
            chosen.append(effective_default)
    result = {}
    for selector in chosen:
        model = tiers[selector]["model"] if selector in tiers else selector
        if selector not in tiers and model not in levels and model != effective_default:
            raise ValueError("Model selector is not a configured alias or model ID.")
        aliases = [alias for alias, route in tiers.items() if route["model"] == model]
        defaults = {tiers[alias]["thinking"] for alias in aliases}
        default = tiers[selector]["thinking"] if selector in tiers else (defaults.pop() if len(defaults) == 1 else None)
        result.setdefault(model, {
            "selector": selector, "model": model, "aliases": aliases,
            "default_thinking": default, "effective_thinking": thinking_override or default,
            "supported_thinking": levels.get(model, []),
            "continuous": bool(CONTINUOUS_TIERS.intersection(aliases)),
        })
    return list(result.values())


def save_evidence(result, path):
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(clean(result), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def decode_result(response):
    if response.isError:
        error = clean("\n".join(block.text for block in response.content if block.type == "text"))
        raise ValueError(error or "MCP tool returned an error without text.")
    if response.structuredContent is not None:
        return response.structuredContent
    return json.loads(response.content[0].text)


def records_match(project, data, message):
    try:
        metadata = Path(data["metadata_path"]).resolve(strict=True)
        discussion = Path(data["discussion_path"]).resolve(strict=True)
        if not metadata.is_relative_to(project) or not discussion.is_relative_to(project):
            return False
        journal = json.loads(metadata.read_bytes())
        saved = journal["turns"][-1]
        return (
            journal["interaction_id"] == data["interaction_id"]
            and saved["interaction_id"] == data["interaction_id"]
            and saved["previous_interaction_id"] == data["previous_interaction_id"]
            and saved["message"] == message and saved["answer"] == data["answer"]
            and saved["usage"] == data["usage"] and saved["parameters"] == data["parameters"]
            and saved["tool_calls"] == data["tool_calls"] and saved["sources"] == data["sources"]
            and message in discussion.read_text(encoding="utf-8")
            and data["answer"] in discussion.read_text(encoding="utf-8")
        )
    except (OSError, KeyError, IndexError, ValueError, TypeError):
        return False


def mark(ok):
    return "PASS" if ok else "FAIL"


def search_verdict(data):
    grounding = data["usage"].get("grounding_tool_count") or []
    observed = data["tool_calls"].get("google_search", 0) > 0 or any(
        str(item.get("type", "")).lower().startswith("google_search") and item.get("count", 0) > 0
        for item in grounding
    )
    if not observed:
        return "PENDING"
    return mark(bool(data["sources"] or data["search_queries"] or grounding))


async def call(client, evidence, output, project, model, phase, message,
               *, selector=None, thinking=None, policy="new", session_id=None, search=False, check=None):
    params = {
        "message": message, "project_dir": str(project), "model": selector or model["selector"],
        "context_policy": policy, "search": "on" if search else "off",
    }
    if session_id is not None:
        params["session_id"] = session_id
    if thinking is not None:
        params["thinking"] = thinking
        if thinking == "xhigh":
            params["max_output_tokens"] = 16384
    intended_level = thinking if thinking is not None else model["effective_thinking"]
    for retry in (0, 1):
        row = {
            "phase": phase, "selector": params["model"], "expected_model": model["model"],
            "expected_thinking": intended_level, "explicit_thinking": thinking,
            "policy": policy, "search_enabled": search, "retry": retry,
        }
        started = perf_counter()
        try:
            response = await client.call_tool("gemini_collaborate", params)
            data = decode_result(response)
        except Exception as exc:
            row.update(status="error", verdict="FAIL", error=clean(str(exc)) if isinstance(exc, ValueError)
                       else type(exc).__name__, attempts=None)
        else:
            row.update({key: data.get(key) for key in (
                "parameters", "status", "response_status", "response_model", "error", "usage",
                "tool_calls", "search_queries", "sources", "attempts", "interaction_id",
                "previous_interaction_id", "session_id", "metadata_path", "discussion_path", "attempt_log_path",
                "answer",
            )})
            if data["status"] == "completed":
                reported = data.get("response_model")
                checks = {
                    "wire_model": mark(data["parameters"]["model"] == model["model"]),
                    "provider_model": mark(reported.removeprefix("models/") == model["model"]) if reported else "PENDING",
                    "thinking": mark(data["parameters"]["thinking"] == intended_level),
                    "interaction_id": mark(isinstance(data["interaction_id"], str) and bool(data["interaction_id"].strip())),
                    "usage": mark(bool(data["usage"].get("total_tokens"))),
                    "answer": mark(bool(data["answer"].strip())),
                    "record": mark(records_match(project, data, message)),
                }
                if search:
                    checks["search_config"] = mark(data["parameters"]["search_enabled"])
                    checks["search"] = search_verdict(data)
                if check:
                    checks.update(check(data))
                row["checks"] = checks
                # A missing provider model echo is reported separately. The exact SDK selector can still be checked.
                essential = [value for key, value in checks.items() if key != "provider_model" or value != "PENDING"]
                row["verdict"] = "FAIL" if "FAIL" in essential else "PENDING" if "PENDING" in essential else "PASS"
            else:
                row["verdict"] = "FAIL"
        row["elapsed_seconds"] = round(perf_counter() - started, 3)
        retries = sum(previous["retry"] for previous in evidence["calls"])
        row["retry_scheduled"] = (
            retry == 0 and retries < 2 and row["attempts"] == 1
            and bool(re.search(r"\(HTTP 503\)", row.get("error") or ""))
        )
        evidence["calls"].append(row)
        save_evidence(evidence, output)
        print(f"{model['model']} {phase} {row['verdict']} {row['elapsed_seconds']:.1f}s", flush=True)
        if not row["retry_scheduled"]:
            return row
        # Retry only after a single server attempt. Cap the run at two 503 retries.
        await asyncio.sleep(2 ** (retries + 1))


def latex_check(data):
    answer = data["answer"]
    return {"markdown_latex": mark(
        ("$" in answer or r"\[" in answer or r"\(" in answer)
        and r"\hbar" in answer and ("[" in answer or r"\lbrack" in answer)
    )}


def choose_override(model):
    preferred = ("xhigh", "medium", "low", "high", "minimal")
    return next((level for level in preferred
                 if level in model["supported_thinking"] and level != model["effective_thinking"]), None)


async def check_model(client, evidence, output, project, model, no_search):
    async def probe(phase, message, **kwargs):
        return await call(client, evidence, output, project, model, phase, message, **kwargs)

    if model["model"] not in evidence["skip_default_for"]:
        smoke = await probe("smoke", LATEX_PROMPT, check=latex_check)
        if re.search(r"\(HTTP (?:400|401|403|404)\)", smoke.get("error") or ""):
            evidence["omissions"].append({
                "model": model["model"], "status": "SKIPPED", "phase": "dependent_probes",
                "reason": smoke["error"],
            })
            return
    if not model["continuous"]:
        if not no_search:
            await probe("search", SEARCH_PROMPT, search=True)
        return

    marker = "LATTICE-" + secrets.token_hex(6).upper()
    start_message = f"For this synthetic test, remember the verification marker {marker}. Reply with only OK."
    start = await probe("context_start", start_message,
                        check=lambda data: {"marker_ack": mark(data["answer"].strip().strip('.*"').upper() == "OK")})
    if start.get("status") != "completed":
        evidence["omissions"].append({
            "model": model["model"], "status": "SKIPPED", "phase": "context_continue_and_fresh",
            "reason": "No successful context-start interaction.",
        })
        if not no_search:
            await probe("search", SEARCH_PROMPT, search=True)
        return
    current = await probe("context_continue", RECALL_PROMPT, selector=model["model"], thinking=choose_override(model),
                          policy="continue", session_id=start["session_id"], check=lambda data: {
                              "context_previous_id": mark(data["previous_interaction_id"] == start["interaction_id"]),
                              "context_marker": mark(marker in data["answer"]),
                              "context_session": mark(data["session_id"] == start["session_id"]),
                          })
    journal = Path(start["metadata_path"])
    discussion = Path(start["discussion_path"])
    before = journal.read_bytes()
    discussion_before = discussion.read_bytes()
    topic = "fresh" if no_search else "search_fresh"
    message = ABSENCE_PROMPT if no_search else f"{SEARCH_PROMPT}\n{ABSENCE_PROMPT}"
    await probe(topic, message, policy="fresh", session_id=start["session_id"], search=not no_search,
                check=lambda data: {
                    "fresh_previous_id": mark(data["previous_interaction_id"] is None),
                    "fresh_session": mark(data["session_id"] != start["session_id"]),
                    "fresh_marker": mark(marker not in data["answer"] and re.search(
                        r"MARKER:\s*ABSENT", data["answer"].replace("*", "").replace(chr(96), ""), re.IGNORECASE)),
                    "original_unchanged": mark(journal.read_bytes() == before and discussion.read_bytes() == discussion_before),
                    "prior_chain_advanced": mark(current["status"] == "completed"
                                                  and json.loads(before)["interaction_id"] == current["interaction_id"]),
                })


async def run_mcp(server, result, output, project, live, no_search):
    timeout = timedelta(seconds=result["config"]["configured_tool_timeout_sec"] + 10)
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timeout) as client:
            await client.initialize()
            tools = await client.list_tools()
            matches = [tool for tool in tools.tools if tool.name == "gemini_collaborate"]
            if len(matches) != 1 or not {"model", "thinking", "context_policy", "search"}.issubset(
                matches[0].inputSchema["properties"]
            ):
                raise ValueError("gemini_collaborate or its model controls were not found in MCP discovery.")
            result["mcp_discovery"] = "PASS"
            save_evidence(result, output)
            if live:
                for model in result["models"]:
                    await check_model(client, result, output, project, model, no_search)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly authorize paid generation and Grounding.")
    parser.add_argument("--model", action="append", metavar="ALIAS_OR_ID", help="Repeat to select several models.")
    parser.add_argument("--skip-default", action="append", metavar="ALIAS_OR_ID", default=[],
                        help="Skip a default smoke probe already run through MCP.")
    parser.add_argument("--no-search", action="store_true", help="Skip paid Google Search Grounding probes.")
    parser.add_argument("--output", type=Path, help="Write a JSON evidence file here.")
    parser.add_argument("--config", type=Path, default=config_path(), help="Codex config.toml to inspect.")
    args = parser.parse_args()
    result = {"started_utc": datetime.now(timezone.utc).isoformat(), "live": args.live, "calls": [], "omissions": []}
    project = None
    try:
        server, result["config"] = get_server(args.config, args.live)
        tiers, levels, output_limits = load_model_routes()
        config = result["config"]
        result["tiers"] = tiers
        result["output_token_limits"] = output_limits
        result["models"] = select_models(tiers, levels, args.model, config["configured_default_model"],
                                        config["configured_thinking_override"])
        result["skip_default_for"] = [
            model["model"] for model in select_models(tiers, levels, args.skip_default,
                config["configured_default_model"], config["configured_thinking_override"])
        ] if args.skip_default else []
        result["planned_calls"] = sum(
            (4 if model["continuous"] else 1 + int(not args.no_search))
            - int(model["model"] in result["skip_default_for"]) for model in result["models"]
        ) if args.live else 0
        if args.live:
            path = args.output.resolve() if args.output else None
            base = path.parent if path else Path(tempfile.gettempdir())
            base.mkdir(parents=True, exist_ok=True)
            project = Path(tempfile.mkdtemp(prefix="dual-physicist-model-test-", dir=base)).resolve()
            result["project_dir"] = str(project)
            if args.output is None:
                args.output = project / "results.json"
            print(f"Paid MCP calls planned: {result['planned_calls']}. Evidence: {args.output}", flush=True)
        asyncio.run(run_mcp(server, result, args.output, project, args.live, args.no_search))
        if not args.live:
            checks = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT)
            result["mock_suite"] = mark(checks.returncode == 0)
            print(json.dumps(clean(result), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, ExceptionGroup) as exc:
        result["fatal"] = clean(str(exc))
        print(result["fatal"], file=sys.stderr)
    finally:
        save_evidence(result, args.output)
    return int(
        "fatal" in result or result.get("mock_suite") == "FAIL"
        or any(row["verdict"] == "FAIL" and not row["retry_scheduled"] for row in result["calls"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
