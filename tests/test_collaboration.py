import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from google import genai
from google.genai import interactions, types
from google.genai._interactions import APIStatusError, APITimeoutError
import httpx
import httpx2

from gemini_mcp import gemini_collaborate, make_client


MODEL = "gemini-4-hydrogen"
TEST_KEY = "offline-placeholder-for-key-redaction-test"
ANSWER = "由归一化条件可得 $\\langle\\psi|\\psi\\rangle=1$。"


def response(interaction_id="int-1", answer=ANSWER):
    return interactions.Interaction(
        id=interaction_id,
        status="completed",
        steps=[interactions.ModelOutputStep(content=[interactions.TextContent(text=answer)])],
        usage=interactions.Usage(total_input_tokens=11, total_output_tokens=7, total_tokens=18),
    )


def client_error(code, status, message):
    body = {"error": {"code": code, "status": status, "message": message}}
    reply = httpx.Response(code, request=httpx.Request("POST", "https://example.org/v1/interactions"), json=body)
    return APIStatusError(message, response=reply, body=body)


class CollaborationTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.workspace = Path(stack.enter_context(TemporaryDirectory()))
        self.project = self.workspace / "research project"
        self.project.mkdir()
        stack.enter_context(patch.dict(os.environ, {
            "GEMINI_API_KEY": TEST_KEY,
            "GEMINI_MODEL": MODEL,
            "GEMINI_THINKING": "",
            "GOOGLE_API_KEY": "",
        }))
        self.client = Mock()
        self.client.interactions.create.return_value = response()
        self.factory = stack.enter_context(patch("gemini_mcp.make_client"))
        self.factory.return_value.__enter__.return_value = self.client

    def call(self, message="独立核查归一化条件。", project=None, **kwargs):
        return gemini_collaborate(message, str(project or self.project), **kwargs)

    def session_dir(self, session_id, project=None):
        return (project or self.project) / "research" / "discussions" / session_id

    def read_session(self, session_id, project=None):
        return json.loads((self.session_dir(session_id, project) / "session.json").read_text(encoding="utf-8"))

    def attempt_file(self, session_id):
        return self.project / "research" / ".dual-physicist" / f"{session_id}.json"

    def read_attempt(self, session_id):
        return json.loads(self.attempt_file(session_id).read_text(encoding="utf-8"))

    def test_records_original_messages_usage_and_attachment_hash(self):
        note = self.project / "条件.md"
        payload = "边界条件\n$\\psi(0)=0$\n".encode("utf-8")
        note.write_bytes(payload)
        message = "给出推导。\n\n使用文档中的条件。"
        result = self.call(message, session_id="proof", file_paths=[note.name], search="off")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["session_id"], "proof")
        self.assertEqual(result["answer"], ANSWER)
        self.assertEqual(result["interaction_id"], "int-1")
        self.assertEqual(result["usage"]["total_tokens"], 18)
        req = self.client.interactions.create.call_args.kwargs
        self.assertEqual(req["model"], MODEL)
        self.assertFalse(req.get("tools"))
        self.assertIn("边界条件", str(req["input"]))
        self.assertTrue(req.get("store"))

        session = self.read_session("proof")
        self.assertEqual(len(session["turns"]), 1)
        turn = session["turns"][0]
        self.assertEqual(turn["message"], message)
        self.assertEqual(turn["answer"], ANSWER)
        self.assertIn(hashlib.sha256(payload).hexdigest(), json.dumps(turn["attachments"]))
        discussion = Path(result["discussion_path"])
        self.assertEqual(discussion, self.session_dir("proof") / "discussion.md")
        markdown = discussion.read_text(encoding="utf-8")
        self.assertIn(message, markdown)
        self.assertIn(ANSWER, markdown)
        self.assertNotIn(TEST_KEY, markdown)
        self.assertNotIn(TEST_KEY, json.dumps(session))

    def test_fresh_leaves_chain_head_and_original_record_intact(self):
        create = self.client.interactions.create
        create.side_effect = [response("chain-1"), response("fresh-1"), response("chain-2")]
        first = self.call(session_id="chain", context_policy="new")
        self.assertEqual(first["interaction_id"], "chain-1")
        chain_before = self.read_session("chain")

        fresh = self.call("请独立审核。", session_id="chain", context_policy="fresh")
        self.assertNotEqual(fresh["session_id"], "chain")
        self.assertIsNone(fresh["previous_interaction_id"])
        self.assertEqual(self.read_session("chain"), chain_before)

        second = self.call("检查极限。", session_id="chain", context_policy="continue")
        self.assertEqual(second["previous_interaction_id"], "chain-1")
        self.assertEqual(second["interaction_id"], "chain-2")
        self.assertEqual(len(self.read_session("chain")["turns"]), 2)
        self.assertEqual(len(self.read_session(fresh["session_id"])["turns"]), 1)
        self.assertEqual(
            [call.kwargs.get("previous_interaction_id") for call in create.call_args_list],
            [None, None, "chain-1"],
        )

    def test_same_session_name_is_isolated_between_projects(self):
        other = self.workspace / "other project"
        other.mkdir()
        create = self.client.interactions.create
        create.side_effect = [response("project-a"), response("project-b"), response("project-b-2")]
        self.call("甲项目原文。", session_id="named")
        self.call("乙项目原文。", project=other, session_id="named")
        continued = self.call("乙项目续谈。", project=other, session_id="named", context_policy="continue")
        self.assertEqual(continued["previous_interaction_id"], "project-b")
        self.assertEqual([t["message"] for t in self.read_session("named")["turns"]], ["甲项目原文。"])
        self.assertEqual(
            [t["message"] for t in self.read_session("named", other)["turns"]],
            ["乙项目原文。", "乙项目续谈。"],
        )

    def test_new_rejects_existing_session_and_continue_requires_a_chain(self):
        with self.assertRaises(ValueError):
            self.call(context_policy="continue", session_id="missing")
        self.call(context_policy="new", session_id="existing")
        with self.assertRaises(ValueError):
            self.call(context_policy="new", session_id="existing")
        self.client.interactions.create.assert_called_once()

    def test_api_failure_does_not_advance_head_or_log_secret(self):
        create = self.client.interactions.create
        create.side_effect = [
            response("original"),
            client_error(400, "INVALID_ARGUMENT", f"Sensitive error detail: {TEST_KEY}"),
            response("recovered"),
        ]
        first = self.call(session_id="recover")
        archive = [Path(first[key]) for key in ("metadata_path", "discussion_path")]
        original = [path.read_bytes() for path in archive]
        failed_message = "A failed prompt must stay out of the discussion archive."
        failed = self.call(failed_message, session_id="recover", context_policy="continue")
        self.assertEqual(failed["status"], "error")
        self.assertIsNone(failed["metadata_path"])
        self.assertIsNone(failed["discussion_path"])
        self.assertEqual([path.read_bytes() for path in archive], original)
        attempt = self.read_attempt("recover")
        self.assertEqual(attempt["status"], "error")
        self.assertEqual(attempt["attempts"], 2)
        self.assertNotIn(failed_message, json.dumps(attempt))
        self.assertNotIn(TEST_KEY, json.dumps(attempt))
        self.assertNotIn(TEST_KEY, json.dumps(failed))

        recovered = self.call(session_id="recover", context_policy="continue")
        self.assertEqual(recovered["previous_interaction_id"], "original")
        self.assertEqual(recovered["interaction_id"], "recovered")
        self.assertEqual(len(self.read_session("recover")["turns"]), 2)
        self.assertEqual(create.call_count, 3)

    def test_expired_cloud_context_never_restarts_unprompted(self):
        create = self.client.interactions.create
        missing = client_error(404, "NOT_FOUND", "Previous interaction was not found")
        create.side_effect = [response("expired"), missing]
        self.call(session_id="expired")
        result = self.call(session_id="expired", context_policy="continue")
        self.assertEqual(result["status"], "context_unavailable")
        self.assertEqual(result["previous_interaction_id"], "expired")
        with self.assertRaises(ValueError):
            self.call(session_id="expired", context_policy="continue")
        self.assertEqual(create.call_count, 2)
        self.assertEqual(self.read_session("expired")["turns"][0]["answer"], ANSWER)
        self.assertEqual(len(self.read_session("expired")["turns"]), 1)
        self.assertEqual(self.read_attempt("expired")["status"], "context_unavailable")

    def test_rate_limit_has_one_retry_and_persists_each_attempt(self):
        create = self.client.interactions.create
        rate_limit = client_error(429, "RESOURCE_EXHAUSTED", "Rate limit")
        attempts_seen = []

        def simulate_rate_limit(**kwargs):
            attempts_seen.append(self.read_attempt("limited")["attempts"])
            raise rate_limit

        create.side_effect = simulate_rate_limit
        with patch("gemini_mcp.time.sleep") as sleep:
            failed = self.call(session_id="limited")
        sleep.assert_called_once_with(1)
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["attempts"], 2)
        self.assertEqual(attempts_seen, [1, 2])
        self.assertFalse(self.session_dir("limited").exists())

    def test_read_timeout_is_not_retried(self):
        create = self.client.interactions.create
        error = APITimeoutError(request=httpx2.Request("POST", "https://example.org/v1/interactions"))
        error.__cause__ = httpx2.ReadTimeout("The request might have reached the provider")
        create.side_effect = error
        failed = self.call(session_id="timed-out")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["attempts"], 1)
        self.assertIn("APITimeoutError", self.read_attempt("timed-out")["error"])
        self.assertIsNone(failed["metadata_path"])
        self.assertIsNone(failed["discussion_path"])
        self.assertFalse(self.session_dir("timed-out").exists())
        create.assert_called_once()

    def test_sdk_uses_google_default_deadline_without_implicit_retries(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json=response().model_dump(mode="json", exclude_none=True))

        real_client = genai.Client

        def client_with_mock_transport(*args, http_options, **kwargs):
            self.assertIsNone(http_options.timeout)
            self.assertEqual(http_options.retry_options.attempts, 1)
            options = http_options.model_copy(update={"client_args": {"transport": httpx.MockTransport(handle)}})
            return real_client(*args, http_options=options, **kwargs)

        with patch("gemini_mcp.genai.Client", side_effect=client_with_mock_transport):
            with make_client() as client:
                result = client.interactions.create(model=MODEL, input="Offline check", automatic_continuation=False)

        self.assertEqual(result.status, "completed")
        self.assertEqual(len(requests), 1)
        self.assertIsNone(requests[0].extensions["timeout"]["read"])
        self.assertNotIn("x-server-timeout", requests[0].headers)
        self.assertNotIn("grpc-timeout", requests[0].headers)

    def test_incomplete_reply_keeps_usage_without_archiving_partial_text(self):
        create = self.client.interactions.create
        partial = "Incomplete response fixture"
        create.return_value = response("partial-id", partial).model_copy(update={"status": "incomplete"})
        failed = self.call("Incomplete prompt fixture", session_id="incomplete")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["response_status"], "incomplete")
        self.assertIsNone(failed["metadata_path"])
        self.assertIsNone(failed["discussion_path"])
        self.assertFalse(self.session_dir("incomplete").exists())
        attempt = self.read_attempt("incomplete")
        self.assertEqual(attempt["response_status"], "incomplete")
        self.assertEqual(attempt["usage"]["total_tokens"], 18)
        self.assertNotIn(partial, json.dumps(attempt))
        self.assertNotIn("Incomplete prompt fixture", json.dumps(attempt))

    def test_interrupted_turn_is_recorded_and_cannot_resubmit_automatically(self):
        create = self.client.interactions.create
        create.side_effect = [response("original"), KeyboardInterrupt]
        first = self.call(session_id="interrupted")
        archive = [Path(first[key]) for key in ("metadata_path", "discussion_path")]
        original = [path.read_bytes() for path in archive]
        with self.assertRaises(KeyboardInterrupt):
            self.call(session_id="interrupted", context_policy="continue")
        pending = self.read_attempt("interrupted")
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["attempts"], 2)
        self.assertEqual([path.read_bytes() for path in archive], original)
        with self.assertRaises(ValueError):
            self.call(session_id="interrupted", context_policy="auto")
        self.assertEqual(create.call_count, 2)

    def test_first_interrupted_turn_never_creates_a_discussion(self):
        create = self.client.interactions.create
        create.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.call(session_id="first-interrupted")
        self.assertEqual(self.read_attempt("first-interrupted")["status"], "pending")
        self.assertFalse(self.session_dir("first-interrupted").exists())
        with self.assertRaises(ValueError):
            self.call(session_id="first-interrupted")
        create.assert_called_once()

    def test_one_session_continues_past_eight_attempts_including_a_failure(self):
        attempt_count = 10
        create = self.client.interactions.create
        create.side_effect = [
            response("int-1"), client_error(400, "INVALID_ARGUMENT", "Synthetic failure"),
            *(response(f"int-{number}") for number in range(3, attempt_count + 1)),
        ]
        first = self.call(session_id="long-chain", context_policy="new")
        self.assertEqual(first["status"], "completed")
        failed = self.call(session_id="long-chain", context_policy="continue")
        self.assertEqual(failed["status"], "error")
        previous = first["interaction_id"]
        for number in range(3, attempt_count + 1):
            continued = self.call(session_id="long-chain", context_policy="continue")
            self.assertEqual(continued["status"], "completed")
            self.assertEqual(continued["previous_interaction_id"], previous)
            self.assertEqual(continued["interaction_id"], f"int-{number}")
            previous = continued["interaction_id"]

        self.assertEqual(create.call_count, attempt_count)
        self.assertEqual(self.read_attempt("long-chain")["attempts"], attempt_count)
        record = self.read_session("long-chain")
        self.assertEqual(record["interaction_id"], previous)
        self.assertEqual(len(record["turns"]), attempt_count - 1)

    def test_concurrent_turn_cannot_reuse_the_same_chain_head(self):
        entered = Event()
        release = Event()

        def hold_request(**kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "test never released the simulated API request")
            return response()

        self.client.interactions.create.side_effect = hold_request
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(self.call, session_id="concurrent")
            try:
                self.assertTrue(entered.wait(5), "the simulated API request never started")
                with self.assertRaisesRegex(ValueError, "turn in progress"):
                    self.call(session_id="concurrent")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["status"], "completed")
        self.client.interactions.create.assert_called_once()

    def test_google_search_defaults_on_and_off_is_explicit(self):
        create = self.client.interactions.create
        for settings in ({}, {"search": "auto"}, {"search": "on"}):
            with self.subTest(settings=settings):
                result = self.call(**settings)
                self.assertEqual(create.call_args.kwargs["tools"], [{"type": "google_search"}])
                self.assertTrue(result["parameters"]["search_enabled"])
        result = self.call(search="off")
        self.assertFalse(create.call_args.kwargs.get("tools"))
        self.assertFalse(result["parameters"]["search_enabled"])

    def test_explicit_model_thinking_and_output_controls_take_priority(self):
        explicit_id = "gemini-3.1-flash-lite"
        with patch.dict(os.environ, {"GEMINI_MODEL": "research", "GEMINI_THINKING": "high"}):
            result = self.call(
                search="on", mode="critique", model=explicit_id, thinking="low", max_output_tokens=512
            )
        self.assertEqual(result["status"], "completed")
        parameters = self.client.interactions.create.call_args.kwargs
        self.assertEqual(parameters["model"], explicit_id)
        self.assertIn("google_search", str(parameters["tools"]))
        config = parameters["generation_config"]
        self.assertEqual(config["thinking_level"], "low")
        self.assertEqual(config["max_output_tokens"], 512)

    def test_model_output_limits_are_validated_before_generation(self):
        create = self.client.interactions.create
        for selector, generation_limit in (("deep", 32768), ("research", 65536)):
            with self.subTest(selector=selector):
                self.call(model=selector)
                self.assertEqual(create.call_args.kwargs["generation_config"]["max_output_tokens"], 32768)
                self.call(model=selector, max_output_tokens=generation_limit)
                self.assertEqual(
                    create.call_args.kwargs["generation_config"]["max_output_tokens"], generation_limit
                )
        for selector in ("deep", "gemini-4-carbon"):
            with self.subTest(selector=selector), self.assertRaisesRegex(ValueError, "32768"):
                self.call(model=selector, max_output_tokens=32769)
        self.assertEqual(create.call_count, 4)

    def test_model_aliases_apply_their_own_defaults_without_mode_binding(self):
        for alias, model, thinking in (
            ("economy", "gemini-3.1-flash-lite", "low"),
            ("fast", "gemini-3.8-flash", "medium"),
            ("research", "gemini-4-hydrogen", "high"),
            ("deep", "gemini-4-carbon", "high"),
        ):
            with self.subTest(alias=alias):
                result = self.call(mode="critique", model=alias, session_id=alias)
                request = self.client.interactions.create.call_args.kwargs
                self.assertEqual(result["status"], "completed")
                self.assertEqual(request["model"], model)
                self.assertEqual(request["generation_config"]["thinking_level"], thinking)
                turn = self.read_session(alias)["turns"][0]
                self.assertEqual(turn["parameters"]["model"], model)
                self.assertEqual(turn["parameters"]["thinking"], thinking)

    def test_research_is_the_default_without_model_override(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": ""}):
            result = self.call(mode="knowledge")
        request = self.client.interactions.create.call_args.kwargs
        self.assertEqual(result["parameters"]["model_alias"], "research")
        self.assertEqual(request["model"], MODEL)
        self.assertEqual(request["generation_config"]["thinking_level"], "high")

    def test_incompatible_explicit_thinking_is_rejected_before_generation(self):
        with self.assertRaises(ValueError):
            self.call(model="economy", thinking="xhigh")
        self.client.interactions.create.assert_not_called()

    def test_unlisted_exact_model_requires_capabilities_for_thinking_override(self):
        unlisted = "gemini-offline-unregistered"
        result = self.call(model=unlisted)
        request = self.client.interactions.create.call_args.kwargs
        self.assertEqual(request["model"], unlisted)
        self.assertNotIn("thinking_level", request["generation_config"])
        self.assertIsNone(result["parameters"]["thinking"])
        with self.assertRaises(ValueError):
            self.call(model=unlisted, thinking="low")
        self.client.interactions.create.assert_called_once()

    def test_continuation_keeps_the_exact_model_and_allows_thinking_override(self):
        create = self.client.interactions.create
        create.side_effect = [response("research-1"), response("research-2"), response("economy-1")]
        self.call(session_id="pinned", model="research")
        with patch.dict(os.environ, {"GEMINI_MODEL": "fast"}):
            self.call(session_id="pinned", context_policy="continue", thinking="medium")
        request = create.call_args.kwargs
        self.assertEqual(request["model"], MODEL)
        self.assertEqual(request["generation_config"]["thinking_level"], "medium")
        self.assertEqual(request["previous_interaction_id"], "research-1")
        original = self.read_session("pinned")

        with self.assertRaises(ValueError):
            self.call(session_id="pinned", context_policy="continue", model="economy")
        fresh = self.call(session_id="pinned", context_policy="fresh", model="economy")
        request = create.call_args.kwargs
        self.assertEqual(request["model"], "gemini-3.1-flash-lite")
        self.assertNotIn("previous_interaction_id", request)
        self.assertNotEqual(fresh["session_id"], "pinned")
        self.assertEqual(self.read_session("pinned"), original)
        self.assertEqual(create.call_count, 3)

    def test_route_remap_protects_the_existing_cloud_chain(self):
        config = self.workspace / "model_routes.toml"
        initial_research_model = 'research = { model = "gemini-offline-research", thinking = "high" }'
        original_routes = f"""
[tiers]
economy = {{ model = "gemini-offline-lite", thinking = "low" }}
fast = {{ model = "gemini-offline-fast", thinking = "medium" }}
{initial_research_model}
deep = {{ model = "gemini-offline-deep", thinking = "high" }}

[thinking_levels]
"gemini-offline-lite" = ["low"]
"gemini-offline-fast" = ["medium"]
"gemini-offline-research" = ["medium", "high"]
"gemini-offline-deep" = ["high"]
"""
        config.write_text(original_routes, encoding="utf-8")
        create = self.client.interactions.create
        create.side_effect = [response("pinned-1"), response("pinned-2"), response("separate-1")]
        with patch("gemini_mcp.ROUTES_FILE", config):
            first = self.call(session_id="remap", model="research")
            self.assertEqual(first["parameters"]["model"], "gemini-offline-research")
            self.assertEqual(first["parameters"]["model_alias"], "research")
            config.write_text(
                original_routes.replace(
                    initial_research_model, 'research = { model = "gemini-offline-deep", thinking = "high" }',
                ), encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                self.call(session_id="remap", context_policy="continue", model="research")
            continued = self.call(session_id="remap", context_policy="continue", thinking="medium")
            request = create.call_args.kwargs
            self.assertEqual(request["model"], "gemini-offline-research")
            self.assertEqual(request["previous_interaction_id"], "pinned-1")
            self.assertIsNone(continued["parameters"]["model_alias"])
            prior_record = self.read_session("remap")
            fresh = self.call(session_id="remap", context_policy="fresh", model="research")

        self.assertEqual(fresh["parameters"]["model"], "gemini-offline-deep")
        self.assertEqual(self.read_session("remap"), prior_record)
        self.assertNotEqual(fresh["session_id"], "remap")
        self.assertNotIn("previous_interaction_id", create.call_args.kwargs)
        self.assertEqual(create.call_count, 3)

    def test_pre_routing_record_with_no_alias_still_continues_its_model(self):
        create = self.client.interactions.create
        create.side_effect = [response("legacy-1"), response("legacy-2")]
        first = self.call(session_id="legacy", model=MODEL)
        session_file = Path(first["metadata_path"])
        record = self.read_session("legacy")
        record.pop("model_tier", None)
        record["turns"][0]["parameters"].pop("model_alias", None)
        record["turns"][0].pop("tool_calls", None)
        session_file.write_text(json.dumps(record), encoding="utf-8")
        self.attempt_file("legacy").unlink()

        with patch.dict(os.environ, {"GEMINI_MODEL": "economy"}):
            updated = self.call(session_id="legacy", context_policy="continue")
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(create.call_args.kwargs["model"], MODEL)
        self.assertEqual(create.call_args.kwargs["previous_interaction_id"], "legacy-1")
        self.assertEqual(self.read_session("legacy")["turns"][0], record["turns"][0])
        self.assertEqual(self.read_attempt("legacy")["attempts"], 2)

    def test_provider_failure_never_switches_models(self):
        create = self.client.interactions.create
        create.side_effect = client_error(403, "PERMISSION_DENIED", "Model unavailable")
        result = self.call(model="deep", session_id="denied")
        self.assertEqual(result["status"], "error")
        create.assert_called_once()
        self.assertEqual(create.call_args.kwargs["model"], "gemini-4-carbon")
        self.assertEqual(self.read_attempt("denied")["status"], "error")
        self.assertFalse(self.session_dir("denied").exists())

    def test_installed_sdk_serializes_controls_and_parses_grounded_output(self):
        requests = []
        source_url = "https://example.org/grounded-source"
        hidden_thought = "private-thought-fixture"
        provider_model = MODEL + "-served-version"
        search_queries = ["normalization", "boundary condition"]
        usage = {
            "total_input_tokens": 27,
            "total_output_tokens": 7,
            "total_thought_tokens": 8,
            "total_cached_tokens": 5,
            "total_tokens": 42,
            "grounding_tool_count": [{"type": "google_search", "count": 1}],
        }
        attachment = self.project / "spectral-figure.pdf"
        pdf_payload = b"%PDF-1.4\n%%EOF\n"
        attachment.write_bytes(pdf_payload)

        def handle(request):
            self.assertEqual(request.method, "POST")
            self.assertTrue(request.url.path.endswith("/interactions"))
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "id": "sdk-fixture",
                    "model": provider_model,
                    "steps": [
                        {"type": "thought", "summary": [{"type": "text", "text": hidden_thought}]},
                        {
                            "type": "google_search_call",
                            "id": "search-fixture",
                            "search_type": "web_search",
                            "arguments": {"queries": search_queries},
                        },
                        {
                            "type": "model_output",
                            "content": [
                                {
                                    "type": "text",
                                    "text": ANSWER,
                                    "annotations": [
                                        {"type": "url_citation", "url": source_url, "title": "Fixture"}
                                    ],
                                }
                            ],
                        },
                    ],
                    "usage": usage,
                },
            )

        self.factory.return_value = genai.Client(
            api_key=TEST_KEY,
            vertexai=False,
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(handle)}),
        )
        updated = self.call(
            search="on", thinking="low", session_id="grounded", file_paths=[attachment.name], max_output_tokens=500
        )
        self.assertEqual(updated["status"], "completed")
        self.assertEqual(updated["answer"], ANSWER)
        self.assertEqual(updated["response_model"], provider_model)
        self.assertEqual(updated["usage"], usage)
        self.assertEqual(updated["search_queries"], search_queries)
        self.assertEqual(updated["tool_calls"], {"google_search": 1})
        self.assertIn(source_url, json.dumps(updated["sources"]))
        self.assertNotIn(hidden_thought, json.dumps(updated))
        session = self.read_session("grounded")
        turn = session["turns"][0]
        self.assertEqual(turn["usage"], usage)
        self.assertEqual(turn["response_model"], provider_model)
        self.assertEqual(turn["search_queries"], search_queries)
        self.assertEqual(turn["tool_calls"], {"google_search": 1})
        self.assertNotIn(hidden_thought, json.dumps(session))
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["model"], MODEL)
        self.assertEqual(requests[0]["tools"], [{"type": "google_search"}])
        self.assertEqual(requests[0]["generation_config"]["thinking_level"], "low")
        self.assertEqual(requests[0]["generation_config"]["max_output_tokens"], 500)
        user_input = requests[0]["input"][0]
        self.assertEqual(user_input["type"], "user_input")
        document = user_input["content"][-1]
        self.assertEqual(document["type"], "document")
        self.assertEqual(document["mime_type"], "application/pdf")
        self.assertEqual(base64.b64decode(document["data"], validate=True), pdf_payload)

    def test_rejects_invalid_projects_sessions_and_attachments_before_api_call(self):
        outside = self.workspace / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        environment = self.project / ".env.local"
        environment.write_text("GEMINI_API_KEY=fake", encoding="utf-8")
        hidden_git = self.project / ".git"
        hidden_git.mkdir()
        (hidden_git / "config").write_text("private", encoding="utf-8")
        for description, values in (
            ("relative project", {"project": Path("relative")}),
            ("missing project", {"project": self.workspace / "missing"}),
            ("non-directory project", {"project": outside}),
            ("unsafe session id", {"session_id": "../escape"}),
            ("parent path", {"file_paths": ["../outside.md"]}),
            ("absolute path outside the project", {"file_paths": [str(outside)]}),
            ("credential file", {"file_paths": [environment.name]}),
            ("private repository config", {"file_paths": [".git/config"]}),
            ("directory attachment", {"file_paths": [str(self.project)]}),
            ("missing file", {"file_paths": ["missing.md"]}),
        ):
            with self.subTest(description=description), self.assertRaises(ValueError):
                self.call(**values)
        self.client.interactions.create.assert_not_called()

    def test_rejects_credentials_in_prompt_and_inside_a_regular_text_attachment(self):
        document = self.project / "equations.md"
        document.write_text(f"Fixture with credential: {TEST_KEY}", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.call(f"Fixture with credential: {TEST_KEY}")
        with self.assertRaises(ValueError):
            self.call(file_paths=[str(document)])
        self.client.interactions.create.assert_not_called()

    def test_rejects_hardlinked_attachment(self):
        outside = self.workspace / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        alias = self.project / "hardlink.md"
        try:
            alias.hardlink_to(outside)
        except OSError as error:
            self.skipTest(f"Filesystem does not permit hard links ({error.__class__.__name__})")
        with self.assertRaises(ValueError):
            self.call(file_paths=[alias.name])
        self.client.interactions.create.assert_not_called()

    def test_rejects_attachment_and_discussion_links(self):
        outside = self.workspace / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        link = self.project / "alias.md"
        try:
            link.symlink_to(outside)
        except OSError as error:
            self.skipTest(f"Environment does not permit symbolic links ({error.__class__.__name__})")
        with self.assertRaises(ValueError):
            self.call(file_paths=[link.name])

        research = self.project / "research"
        research.mkdir()
        escaped = self.workspace / "external directory"
        escaped.mkdir()
        (research / "discussions").symlink_to(escaped, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.call(session_id="escape")
        self.assertEqual(list(escaped.iterdir()), [])
        self.client.interactions.create.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_rejects_existing_windows_junction_for_discussions(self):
        research = self.project / "research"
        research.mkdir()
        escaped = self.workspace / "outside project"
        escaped.mkdir()
        junction = research / "discussions"
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "New-Item -ItemType Junction -Path $env:DP_TEST_LINK -Target $env:DP_TEST_TARGET "
                "-ErrorAction Stop | Out-Null",
            ],
            env={**os.environ, "DP_TEST_LINK": str(junction), "DP_TEST_TARGET": str(escaped)},
            check=True,
            capture_output=True,
            timeout=10,
        )
        self.addCleanup(junction.rmdir)
        with self.assertRaises(ValueError):
            self.call(session_id="escape")
        self.assertEqual(list(escaped.iterdir()), [])
        self.client.interactions.create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
