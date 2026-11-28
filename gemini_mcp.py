"""Local stdio bridge between Codex and the Gemini Developer Interactions API."""

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
import time
import tomllib
from typing import Annotated, Any, Literal
from uuid import uuid4

from google import genai
from google.genai import types
from google.genai._interactions import APIConnectionError, APIError
import httpx
import httpx2
from mcp.server.fastmcp import FastMCP
from pydantic import Field


DEFAULT_TIER = "research"
MODEL_TIERS = ("economy", "fast", "research", "deep")
DEFAULT_OUTPUT_TOKENS = 32_768
MAX_OUTPUT_TOKENS = 65_536
MAX_ATTEMPTS = 8
TIMEOUT_MS = 240_000
MAX_MESSAGE = 128 * 1024
MAX_TEXT = 512 * 1024
MAX_PDF = 4 * 1024 * 1024
MAX_FILES = 8
PROMPT_FILE = Path(__file__).with_name("gemini_physicist.md")
ROUTES_FILE = Path(__file__).with_name("model_routes.toml")
SESSION_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
MODEL_NAME = re.compile(r"gemini-[a-z0-9][a-z0-9.-]{0,119}")
THINKING_LEVELS = ("minimal", "low", "medium", "high", "xhigh")
TEXT_SUFFIXES = {
    ".bib", ".c", ".cc", ".cpp", ".csv", ".f90", ".h", ".hpp", ".jl", ".json",
    ".m", ".markdown", ".md", ".nb", ".py", ".r", ".rst", ".tex", ".tsv",
    ".txt", ".wl", ".yaml", ".yml",
}
PRIVATE_NAMES = re.compile(
    r"(?:^|[._ -])(?:auth|credentials?|secrets?|passwords?|tokens?|"
    r"api[._ -]?keys?|private[._ -]?keys?|config|settings|service[._ -]?accounts?)"
    r"(?:[._ -]|$)", re.IGNORECASE,
)
WINDOWS_RESERVED = getattr(os.path, "isreserved", lambda part: PureWindowsPath(part).is_reserved())
CREDENTIAL_PATTERN = re.compile(
    r"AIza[A-Za-z0-9_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:ghp_|github_pat_|sk-proj-|ya29\.)[A-Za-z0-9_.-]{12,}|"
    r"\b(?:GEMINI_API_KEY|GOOGLE_API_KEY|AWS_SECRET_ACCESS_KEY|OPENAI_API_KEY)"
    r"\s*[:=]\s*[\"']?[A-Za-z0-9_./+=-]{8,}|"
    r"\bBearer\s+[A-Za-z0-9_.-]{20,}", re.IGNORECASE,
)

mcp = FastMCP("gemini_collaboration")
# Transport debug logs can contain request URLs or headers.
for logger in ("google.genai", "httpx", "httpx2", "httpcore", "httpcore2"):
    logging.getLogger(logger).setLevel(logging.CRITICAL)


def clean(value):
    """Remove credentials from API-controlled output before returning or storing it."""
    if isinstance(value, str):
        key = os.getenv("GEMINI_API_KEY")
        if key:
            value = value.replace(key, "[redacted credential]")
        return CREDENTIAL_PATTERN.sub("[redacted credential]", value)
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    return value


def reject_credentials(value):
    if clean(value) != value:
        raise ValueError("Credential-like content is prohibited in Gemini inputs.")


def load_model_routes():
    try:
        with ROUTES_FILE.open("rb") as config:
            routes = tomllib.load(config)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise ValueError("Could not read model_routes.toml. Check that it exists and is valid TOML.") from None
    tiers = routes.get("tiers")
    capabilities = routes.get("thinking_levels")
    output_limits = routes.get("output_token_limits", {})
    if not isinstance(tiers, dict) or set(tiers) != set(MODEL_TIERS) or not isinstance(capabilities, dict):
        raise ValueError("model_routes.toml must provide the four tiers and a thinking_levels table.")
    for model_id, levels in capabilities.items():
        reject_credentials(model_id)
        if not MODEL_NAME.fullmatch(model_id) or not isinstance(levels, list) or not levels or any(
            not isinstance(level, str) or level not in THINKING_LEVELS for level in levels
        ):
            raise ValueError("thinking_levels must map exact Gemini model IDs to supported thinking levels.")
    for alias, route in tiers.items():
        if not isinstance(route, dict) or set(route) != {"model", "thinking"}:
            raise ValueError(f"Tier {alias} must set model and thinking.")
        model_id, default = route["model"], route["thinking"]
        if not isinstance(model_id, str) or default not in capabilities.get(model_id, ()):
            raise ValueError(f"Tier {alias} must use a model and default thinking level declared in thinking_levels.")
    if not isinstance(output_limits, dict) or any(
        not MODEL_NAME.fullmatch(model_id) or type(limit) is not int or not 32 <= limit <= MAX_OUTPUT_TOKENS
        for model_id, limit in output_limits.items()
    ):
        raise ValueError("output_token_limits must map exact Gemini model IDs to supported output caps.")
    return tiers, capabilities, output_limits


def select_model(record, model, thinking):
    tiers, capabilities, output_limits = load_model_routes()
    pinned_model = record["model"]
    selector = model if model is not None else pinned_model or os.getenv("GEMINI_MODEL") or DEFAULT_TIER
    reject_credentials(selector)
    alias = selector if selector in tiers else None
    model_id = tiers[alias]["model"] if alias else selector
    if not MODEL_NAME.fullmatch(model_id):
        raise ValueError("model must be economy, fast, research, deep, or an exact Gemini API model ID.")
    if pinned_model and model_id != pinned_model:
        raise ValueError("Choose a new or fresh session to change the model.")

    if alias is None and model is None and pinned_model:
        original_alias = record.get("model_tier")
        if tiers.get(original_alias, {}).get("model") == model_id:
            alias = original_alias
    if alias:
        default_thinking = tiers[alias]["thinking"]
    else:
        defaults = {route["thinking"] for route in tiers.values() if route["model"] == model_id}
        default_thinking = defaults.pop() if len(defaults) == 1 else None
    level = thinking if thinking is not None else os.getenv("GEMINI_THINKING") or default_thinking
    if level is not None:
        if model_id not in capabilities:
            raise ValueError("Thinking levels for this model are unknown. Omit the override or configure thinking_levels.")
        if level not in capabilities[model_id]:
            levels = ", ".join(capabilities[model_id])
            raise ValueError(f"Unsupported thinking level for {model_id}. Supported levels: {levels}.")
    return model_id, alias, level, output_limits.get(model_id, MAX_OUTPUT_TOKENS)


def checked_path(path, *, missing_leaf=False):
    """Reject symlinks and Windows reparse points at every level."""
    current = Path(path.anchor)
    for index, part in enumerate(path.parts[1:], start=1):
        reserved = os.name == "nt" and (
            WINDOWS_RESERVED(part)
            or part.endswith((" ", "."))
            or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
        )
        if part == ".." or reserved:
            raise ValueError("Parent traversal and reserved path names are prohibited.")
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if missing_leaf and index == len(path.parts) - 1:
                return None
            raise ValueError("The requested project path or file does not exist.") from None
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Symbolic links, junctions and reparse points are prohibited.")
    return path.lstat()


def project_root(project_dir):
    reject_credentials(project_dir)
    path = Path(project_dir)
    if not path.is_absolute() or path == Path(path.anchor) or path.anchor.startswith("\\\\"):
        raise ValueError("project_dir must be an existing non-root absolute local directory.")
    if not stat.S_ISDIR(checked_path(path).st_mode):
        raise ValueError("project_dir must be a regular project directory.")
    path = path.resolve(strict=True)
    reject_credentials(str(path))
    if any(part.lower() in {".git", ".ssh", ".aws", ".gnupg", ".sandbox-secrets"}
           for part in path.parts):
        raise ValueError("Credential and repository metadata directories are prohibited.")
    if path.name.startswith("."):
        raise ValueError("project_dir must be a regular project directory.")
    return path


def regular_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Only regular files with one filesystem link are allowed.")


def read_bytes(path, limit=None):
    before = checked_path(path)
    regular_file(before)
    if limit is not None and before.st_size > limit:
        raise ValueError("Attachment exceeds the size limit.")
    with path.open("rb") as file:
        opened = os.fstat(file.fileno())
        regular_file(opened)
        if not os.path.samestat(before, opened) or not os.path.samestat(checked_path(path), opened):
            raise ValueError("File changed while opening it.")
        data = file.read() if limit is None else file.read(limit + 1)
        after = os.fstat(file.fileno())
    if (after.st_size, after.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns):
        raise ValueError("File changed while reading it.")
    if limit is not None and len(data) > limit:
        raise ValueError("Attachment exceeds the size limit.")
    return data


def read_attachments(root, file_paths):
    if len(file_paths) > MAX_FILES:
        raise ValueError("At most eight explicitly selected attachments are allowed.")
    contents, inventory = [], []
    seen = set()
    text_bytes = pdf_bytes = 0
    for item in file_paths:
        reject_credentials(item)
        path = Path(item)
        if not path.is_absolute():
            if path.anchor:
                raise ValueError("Attachment paths must be project-relative or absolute.")
            path = root / path
        if not path.is_relative_to(root):
            raise ValueError("Attachments must stay inside project_dir.")
        checked_path(path)
        path = path.resolve(strict=True)
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise ValueError("Attachments must stay inside project_dir.") from None
        if any(part == ".." or part.startswith(".") or PRIVATE_NAMES.search(part)
               for part in relative.parts):
            raise ValueError("Hidden, sensitive and parent-traversing attachment paths are prohibited.")
        suffix = path.suffix.lower()
        if suffix not in TEXT_SUFFIXES and suffix != ".pdf":
            raise ValueError("Attachments must be supported UTF-8 research files or PDF.")
        if path in seen:
            raise ValueError("Duplicate attachment path.")
        seen.add(path)
        data = read_bytes(path, MAX_PDF - pdf_bytes if suffix == ".pdf" else MAX_TEXT - text_bytes)
        label = relative.as_posix()
        reject_credentials(label)
        meta = {"path": label, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        if suffix == ".pdf":
            if not data.startswith(b"%PDF-"):
                raise ValueError("The .pdf attachment does not start with a PDF header.")
            if CREDENTIAL_PATTERN.search(data.decode("latin-1")) or (
                (key := os.getenv("GEMINI_API_KEY")) and key.encode() in data
            ):
                raise ValueError("Credential-like content is prohibited in Gemini inputs.")
            pdf_bytes += len(data)
            contents.extend([
                {"type": "text", "text": f"Attached PDF: {label}"},
                {"type": "document", "mime_type": "application/pdf",
                 "data": base64.b64encode(data).decode("ascii")},
            ])
        else:
            try:
                source = data.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("Text attachments must use UTF-8.") from None
            if "\x00" in source:
                raise ValueError("A text attachment contains binary data.")
            reject_credentials(source)
            text_bytes += len(data)
            contents.append({"type": "text", "text": f"Attached file: {label}\n\n{source}"})
        inventory.append(meta)
    return contents, inventory


def directory_exists(path):
    info = checked_path(path, missing_leaf=True)
    if info is None:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("The discussion location is not a regular directory.")
    return True


def ensure_directory(path):
    if not directory_exists(path):
        path.mkdir(exist_ok=True)
        directory_exists(path)


@contextmanager
def session_lock(path):
    existing = checked_path(path, missing_leaf=True)
    if existing is not None:
        regular_file(existing)
    with path.open("a+b") as file:
        opened = os.fstat(file.fileno())
        regular_file(opened)
        if not os.path.samestat(checked_path(path), opened):
            raise ValueError("Session lock changed while opening it.")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("This session already has a turn in progress.") from None
        yield
    # Closing the descriptor releases the OS lock even if the process exits.


def atomic_write(path, text):
    existing = checked_path(path, missing_leaf=True)
    if existing is not None:
        regular_file(existing)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
    ) as temp:
        tmp_path = Path(temp.name)
        try:
            temp.write(text)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            tmp_path.unlink()
            raise
    try:
        checked_path(path, missing_leaf=True)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def save_session(directory, record):
    blocks = [f"# Gemini discussion · {record['session_id']}"]
    for index, turn in enumerate(record["turns"], start=1):
        blocks += [f"## Turn {index} · {turn['timestamp']} · {turn['status']}",
                   "### Codex", turn["message"]]
        if turn["answer"]:
            blocks += ["### Gemini", turn["answer"]]
        if turn["error"]:
            blocks += ["### Status", turn["error"]]
        parameters = turn["parameters"]
        model = parameters["model"]
        thinking = parameters["thinking"] or "provider default"
        usage_fields = {
            "total_input_tokens": "input",
            "total_output_tokens": "output",
            "total_thought_tokens": "thinking",
            "total_cached_tokens": "cached",
        }
        usage = [f"{label} {turn['usage'][key]}" for key, label in usage_fields.items() if key in turn["usage"]]
        call_details = [f"Model requested: `{model}`", f"Thinking: `{thinking}`"]
        if turn.get("response_model"):
            call_details.append(f"Model reported: `{turn['response_model']}`")
        if usage:
            call_details.append("Tokens: " + ", ".join(usage))
        if turn.get("tool_calls"):
            call_details.append("Reported tool calls: " + ", ".join(
                f"{name} ({count})" for name, count in turn["tool_calls"].items()
            ))
        blocks.append("\n".join(f"- {item}" for item in call_details))
        if turn["attachments"]:
            blocks += ["### Attachment versions"] + [
                f"- `{item['path']}` · SHA-256 `{item['sha256']}`"
                for item in turn["attachments"]
            ]
        if turn["sources"]:
            blocks += ["### Sources reported by Gemini"] + [
                f"- {item.get('title') or 'Source'} — {item['url']}" for item in turn["sources"]
            ]
    atomic_write(directory / "discussion.md", "\n\n".join(blocks) + "\n")
    atomic_write(directory / "session.json", json.dumps(record, ensure_ascii=False, indent=2) + "\n")


def make_client():
    return genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        vertexai=False,
        http_options=types.HttpOptions(
            base_url="https://generativelanguage.googleapis.com",
            api_version="v1", timeout=TIMEOUT_MS,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def as_dict(obj):
    if isinstance(obj, dict):
        return obj
    return obj.model_dump(mode="json", exclude_none=True) if obj is not None else {}


def response_data(response):
    sources, queries, output_text = [], [], []
    seen = set()
    tool_calls = {}
    for obj in getattr(response, "steps", None) or []:
        step = as_dict(obj)
        step_type = step.get("type") or ""
        if step_type.endswith("_call"):
            name = step_type.removesuffix("_call")
            tool_calls[name] = tool_calls.get(name, 0) + 1
        if step_type == "google_search_call":
            queries.extend((step.get("arguments") or {}).get("queries") or [])
        if step_type != "model_output":
            continue
        for content in step.get("content") or []:
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                output_text.append(content["text"])
            for annotation in content.get("annotations") or []:
                url = annotation.get("url", annotation.get("uri"))
                if annotation.get("type") == "url_citation" and isinstance(url, str) and url not in seen:
                    seen.add(url)
                    sources.append({**annotation, "url": url})
    answer = "\n\n".join(output_text) if output_text else getattr(response, "output_text", None)
    return {
        "answer": clean(answer or ""), "usage": clean(as_dict(getattr(response, "usage", None))),
        "sources": clean(sources), "search_queries": clean(queries), "tool_calls": clean(tool_calls),
    }


def call_api(request, state_path, state, turn, remaining):
    connect_errors = (httpx.ConnectError, httpx.ConnectTimeout, httpx2.ConnectError, httpx2.ConnectTimeout)
    with make_client() as client:
        for _ in range(min(2, remaining)):
            turn["attempts"] += 1
            state["attempts"] += 1
            state.update(status="pending", timestamp=turn["timestamp"], error=None, response_status=None, usage={})
            # Record the attempt before sending a request that may be billed.
            atomic_write(state_path, json.dumps(state) + "\n")
            try:
                return client.interactions.create(**request)
            except (APIError, *connect_errors) as exc:
                retryable = (
                    isinstance(exc, connect_errors)
                    or isinstance(exc, APIConnectionError) and isinstance(exc.__cause__, connect_errors)
                    or isinstance(exc, APIError) and exc.status_code == 429
                )
                if not retryable or turn["attempts"] >= min(2, remaining):
                    raise
                time.sleep(1)
    raise RuntimeError("No API attempt was available.")


def run_turn(directory, record, state_path, state, turn, request):
    remaining = MAX_ATTEMPTS - state["attempts"]
    if remaining <= 0:
        raise ValueError("This research session reached its eight-attempt budget.")
    try:
        response = call_api(request, state_path, state, turn, remaining)
        remote_status = getattr(response, "status", None)
        interaction_id = getattr(response, "id", None)
        turn.update(response_status=clean(remote_status), response_model=clean(getattr(response, "model", None)),
                    interaction_id=clean(interaction_id))
        turn.update(response_data(response))
    except (APIConnectionError, httpx.RequestError, httpx2.RequestError) as exc:
        turn.update(status="error", error=(
            f"Gemini transport failed ({type(exc).__name__}). "
            "Check the recorded attempt before resubmitting."
        ))
    except APIError as exc:
        code = exc.status_code
        provider_error = str(exc.body).lower()
        invalid_context = (
            (code == 404 and "model" not in provider_error)
            or (code in {400, 403, 404, 410} and "interaction" in provider_error
                and any(term in provider_error for term in ("invalid", "expired", "not found",
                                                           "not_found", "permission", "deleted")))
        )
        if turn["previous_interaction_id"] and invalid_context:
            turn.update(status="context_unavailable", error=(
                f"Gemini rejected the prior Interaction ID (HTTP {code}). "
                "Rebuild relevant context from the local record in a new session."
            ))
        else:
            description = f"HTTP {code}" if code is not None else type(exc).__name__
            turn.update(status="error", error=f"Gemini Interactions failed ({description}).")
    except Exception as exc:
        turn.update(status="error", error=f"Gemini request failed ({type(exc).__name__}).")
    else:
        if (remote_status == "completed" and interaction_id and clean(interaction_id) == interaction_id
                and turn["answer"].strip()):
            turn["status"] = "completed"
            if not record["interaction_id"]:
                record["model_tier"] = turn["parameters"]["model_alias"]
            record["interaction_id"] = interaction_id
            record["model"] = turn["parameters"]["model"]
            record["turns"].append(turn)
            ensure_directory(directory.parent)
            ensure_directory(directory)
            save_session(directory, record)
        else:
            turn.update(status="error", error="Gemini did not return a complete textual interaction.")
    state.update({key: turn[key] for key in ("status", "timestamp", "error", "response_status", "usage")})
    atomic_write(state_path, json.dumps(state) + "\n")


@mcp.tool()
def gemini_collaborate(
    message: Annotated[str, Field(min_length=1, max_length=MAX_MESSAGE)],
    project_dir: str,
    session_id: str | None = None,
    context_policy: Literal["auto", "new", "continue", "fresh"] = "auto",
    file_paths: list[str] | None = None,
    search: Literal["auto", "on", "off"] = "on",
    mode: Literal["discussion", "explore", "critique", "knowledge", "write"] = "discussion",
    model: Annotated[str, Field(description="economy, fast, research, deep, or an exact Gemini API model ID.")] | None = None,
    thinking: Literal["minimal", "low", "medium", "high", "xhigh"] | None = None,
    max_output_tokens: Annotated[int, Field(ge=32, le=MAX_OUTPUT_TOKENS)] | None = None,
) -> dict[str, Any]:
    """Consult Gemini as an independent physicist and record the exchange in project_dir.

    Reuse a returned session_id for the same line of research. Use fresh for an
    independent review. Attach only user-authorized files explicitly. Google Search
    is enabled by default. Set search to off unless the current material and inherited
    context are both authorized for search.
    Select a model for the research task and error cost. Existing discussions
    retain their model. Thinking can change per turn within that model's levels.
    """
    if not message.strip() or len(message.encode("utf-8")) > MAX_MESSAGE:
        raise ValueError("message must be nonempty and at most 128 KiB in UTF-8.")
    reject_credentials(message)
    root = project_root(project_dir)
    if session_id is not None:
        if not SESSION_NAME.fullmatch(session_id):
            raise ValueError("session_id must use up to 80 lower-case letters, numbers, hyphens or underscores.")
        reject_credentials(session_id)
    if context_policy == "continue" and session_id is None:
        raise ValueError("continue requires a session_id with a completed interaction.")
    if not os.getenv("GEMINI_API_KEY"):
        raise ValueError("GEMINI_API_KEY is missing from the MCP server environment.")

    files, attachments = read_attachments(root, file_paths or [])
    system_prompt = PROMPT_FILE.read_text(encoding="utf-8") + f"\nResearch mode for this turn: {mode}."
    reject_credentials(system_prompt)
    prompt_hash = hashlib.sha256(system_prompt.encode()).hexdigest()

    selected_id = uuid4().hex if context_policy == "fresh" or session_id is None else session_id
    research = root / "research"
    directory = research / "discussions" / selected_id
    state_dir = research / ".dual-physicist"
    state_path = state_dir / f"{selected_id}.json"
    ensure_directory(research)
    ensure_directory(state_dir)
    session_path = directory / "session.json"
    discussion_path = directory / "discussion.md"

    with session_lock(state_dir / f"{selected_id}.lock"):
        existing = None
        if directory_exists(directory.parent) and directory_exists(directory):
            existing = checked_path(session_path, missing_leaf=True)
            if (discussion_file := checked_path(discussion_path, missing_leaf=True)) is not None:
                regular_file(discussion_file)
        if existing is None:
            record = {"version": 1, "session_id": selected_id, "project_dir": str(root), "interaction_id": None,
                      "model": None, "turns": []}
        else:
            if context_policy in {"new", "fresh"}:
                raise ValueError("The requested new session ID already exists.")
            record = json.loads(read_bytes(session_path))
            if (record.get("version") != 1 or record.get("session_id") != selected_id
                    or record.get("project_dir") != str(root)):
                raise ValueError("Session metadata format or identity is invalid.")
        previous = record["interaction_id"]
        if context_policy == "continue" and not previous:
            raise ValueError("continue requires a completed interaction in this project and session.")
        last_turn = record["turns"][-1] if record["turns"] else {}
        if checked_path(state_path, missing_leaf=True) is None:
            state = {"attempts": sum(item["attempts"] for item in record["turns"]),
                     "status": last_turn.get("status"), "timestamp": last_turn.get("timestamp")}
        else:
            state = json.loads(read_bytes(state_path))
        # The archive may have been committed just before the attempt state was updated.
        archived = last_turn.get("status") == "completed" and last_turn.get("timestamp") == state["timestamp"]
        if state["status"] == "context_unavailable" or (state["status"] == "pending" and not archived):
            raise ValueError("This chain is interrupted. Inspect its local record and rebuild in a new session.")
        selected_model, model_alias, selected_thinking, model_cap = select_model(record, model, thinking)
        output_limit = min(DEFAULT_OUTPUT_TOKENS, model_cap) if max_output_tokens is None else max_output_tokens
        if not 32 <= output_limit <= model_cap:
            raise ValueError(f"max_output_tokens for {selected_model} must be between 32 and {model_cap}.")
        generation_config = {"max_output_tokens": output_limit}
        if selected_thinking:
            generation_config["thinking_level"] = selected_thinking
        request = {
            "model": selected_model, "input": [{"type": "text", "text": message}, *files] if files else message,
            "system_instruction": system_prompt, "store": True, "background": False,
            "automatic_continuation": False, "generation_config": generation_config,
        }
        if previous:
            reject_credentials(previous)
            request["previous_interaction_id"] = previous
        search_enabled = search != "off"
        if search_enabled:
            request["tools"] = [{"type": "google_search"}]
        turn = {
            "timestamp": datetime.now(timezone.utc).isoformat(), "status": "pending",
            "message": message, "answer": "", "error": None, "attempts": 0,
            "interaction_id": None, "previous_interaction_id": previous, "attachments": attachments,
            "usage": {}, "sources": [], "search_queries": [], "tool_calls": {},
            "response_status": None, "response_model": None,
            "parameters": {"model": selected_model, "model_alias": model_alias, "thinking": selected_thinking,
                           "max_output_tokens": output_limit, "search": search,
                           "search_enabled": search_enabled, "mode": mode,
                           "context_policy": context_policy, "prompt_sha256": prompt_hash, "api_version": "v1"},
        }
        run_turn(directory, record, state_path, state, turn, request)
        completed = turn["status"] == "completed"
        return {**turn, "session_id": selected_id,
                "discussion_path": str(discussion_path) if completed else None,
                "metadata_path": str(session_path) if completed else None,
                "attempt_log_path": str(state_path)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
