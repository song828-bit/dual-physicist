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
from google.genai._interactions import APIStatusError
import httpx
import httpx2

from gemini_mcp import MAX_ATTEMPTS, gemini_collaborate


MODEL = "gemini-offline-test"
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
        self.call(session_id="recover")
        failed_message = "保留此失败轮次。"
        failed = self.call(failed_message, session_id="recover", context_policy="continue")
        self.assertEqual(failed["status"], "error")
        session = self.read_session("recover")
        self.assertEqual(session["turns"][-1]["message"], failed_message)
        self.assertNotIn(TEST_KEY, json.dumps(session))
        self.assertNotIn(TEST_KEY, json.dumps(failed))

        recovered = self.call(session_id="recover", context_policy="continue")
        self.assertEqual(recovered["previous_interaction_id"], "original")
        self.assertEqual(recovered["interaction_id"], "recovered")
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

    def test_rate_limit_has_one_retry_and_persists_each_attempt(self):
        create = self.client.interactions.create
        rate_limit = client_error(429, "RESOURCE_EXHAUSTED", "Rate limit")
        attempts_seen = []

        def simulate_rate_limit(**kwargs):
            attempts_seen.append(self.read_session("limited")["turns"][-1]["attempts"])
            raise rate_limit

        create.side_effect = simulate_rate_limit
        with patch("gemini_mcp.time.sleep") as sleep:
            failed = self.call(session_id="limited")
        sleep.assert_called_once_with(1)
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["attempts"], 2)
        self.assertEqual(attempts_seen, [1, 2])

    def test_read_timeout_is_not_retried(self):
        create = self.client.interactions.create
        create.side_effect = httpx2.ReadTimeout("The request might have reached the provider")
        failed = self.call(session_id="timed-out")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["attempts"], 1)
        create.assert_called_once()

    def test_interrupted_turn_is_recorded_and_cannot_resubmit_automatically(self):
        create = self.client.interactions.create
        create.side_effect = [response("original"), KeyboardInterrupt]
        self.call(session_id="interrupted")
        with self.assertRaises(KeyboardInterrupt):
            self.call(session_id="interrupted", context_policy="continue")
        pending = self.read_session("interrupted")["turns"][-1]
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["attempts"], 1)
        with self.assertRaises(ValueError):
            self.call(session_id="interrupted", context_policy="auto")
        self.assertEqual(create.call_count, 2)

    def test_one_session_cannot_submit_more_than_its_attempt_budget(self):
        for _ in range(MAX_ATTEMPTS):
            self.assertEqual(self.call(session_id="budget")["status"], "completed")
        with self.assertRaises(ValueError):
            self.call(session_id="budget", context_policy="continue")
        self.assertEqual(self.client.interactions.create.call_count, MAX_ATTEMPTS)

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

    def test_explicit_controls_are_used_and_auto_does_not_enable_search(self):
        self.call(search="auto")
        self.assertFalse(self.client.interactions.create.call_args.kwargs.get("tools"))
        result = self.call(
            search="on", mode="critique", model="gemini-explicit-model", thinking="low", max_output_tokens=512
        )
        self.assertEqual(result["status"], "completed")
        parameters = self.client.interactions.create.call_args.kwargs
        self.assertEqual(parameters["model"], "gemini-explicit-model")
        self.assertIn("google_search", str(parameters["tools"]))
        config = parameters["generation_config"]
        self.assertIn("low", str(config).lower())
        self.assertIn("512", str(config))

    def test_installed_sdk_serializes_controls_and_parses_grounded_output(self):
        requests = []
        source_url = "https://example.org/grounded-source"
        hidden_thought = "private-thought-fixture"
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
                    "steps": [
                        {"type": "thought", "summary": [{"type": "text", "text": hidden_thought}]},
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
                    "usage": {"total_tokens": 42},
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
        self.assertEqual(updated["usage"]["total_tokens"], 42)
        self.assertIn(source_url, json.dumps(updated["sources"]))
        self.assertNotIn(hidden_thought, json.dumps(updated))
        self.assertNotIn(hidden_thought, json.dumps(self.read_session("grounded")))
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
