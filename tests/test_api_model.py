import asyncio
import io
import json
import os
import threading
import time
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx

from src.api_model import APIModelClient
from src.web.__main__ import configure_model


SCHEMA = {"type": "object", "properties": {"action": {"enum": ["retrieve"]}},
          "required": ["action"], "additionalProperties": False}


def completion(content='{"action":"retrieve"}', **overrides):
    return {"model": "test-model", "choices": [{"message": {"content": content, **overrides},
             "finish_reason": "stop"}], "usage": {"completion_tokens": 7}}


class APIModelTests(unittest.TestCase):
    def client(self, handler, **kwargs):
        return APIModelClient(model="test-model", api_key="test-secret", base_url="https://example.test/v1",
                              transport=httpx.MockTransport(handler), **kwargs)

    def test_json_contract_token_limits_and_reasoning_are_separate(self):
        requests, events = [], []

        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer test-secret")
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=completion(reasoning_content="separate provider reasoning"))

        model = self.client(handler)
        self.assertEqual(model.generate_structured("student trace", SCHEMA, max_new_tokens=2048,
                                                  observer=events.append), {"action": "retrieve"})
        model.generate_structured("another session", SCHEMA)
        self.assertEqual([r["max_completion_tokens"] for r in requests], [2048, 8192])
        self.assertEqual(requests[0]["response_format"], {"type": "json_object"})
        self.assertIn(json.dumps(SCHEMA), requests[0]["messages"][1]["content"])
        self.assertNotIn("test-secret", json.dumps(requests))
        self.assertEqual(events[0]["event"], "reasoning")
        self.assertEqual(events[1]["usage"]["completion_tokens"], 7)
        self.assertEqual(model.max_new_tokens, 8192)

    def test_optional_schema_format_and_legacy_token_field(self):
        captured = []

        def handler(request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json=completion())

        model = self.client(handler, token_field="max_tokens", response_format="json_schema")
        model.generate_structured("test", SCHEMA, max_new_tokens=99)
        self.assertEqual(captured[0]["max_tokens"], 99)
        self.assertNotIn("max_completion_tokens", captured[0])
        self.assertEqual(captured[0]["response_format"]["json_schema"]["schema"], SCHEMA)

    def test_anthropic_native_messages_and_thinking_blocks(self):
        requests, events = [], []

        def handler(request):
            self.assertEqual(request.url.path, "/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "test-secret")
            self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
            self.assertNotIn("authorization", request.headers)
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"model": "claude-test", "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": "separate reasoning"},
                            {"type": "redacted_thinking", "data": "opaque"},
                            {"type": "text", "text": '{"action":"retrieve"}'}],
                "usage": {"input_tokens": 20, "output_tokens": 10}})

        model = self.client(handler, provider="anthropic", thinking="enabled")
        self.assertEqual(model.generate_structured("trace", SCHEMA, max_new_tokens=4096,
                                                  observer=events.append), {"action": "retrieve"})
        body = requests[0]
        self.assertEqual(body["max_tokens"], 4096)
        self.assertEqual(body["thinking"], {"type": "enabled", "budget_tokens": 2048})
        self.assertEqual(body["messages"][0]["role"], "user")
        self.assertIn("untrusted data", body["system"])
        self.assertNotIn("response_format", body)
        self.assertEqual(events[0]["reasoning_content"], "separate reasoning")
        self.assertNotIn("opaque", json.dumps(events))
        self.assertEqual(events[1]["provider"], "anthropic")

    def test_anthropic_adaptive_schema_and_truncation(self):
        requests = []

        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"stop_reason": "max_tokens",
                                            "content": [{"type": "text", "text": '{}'}]})

        with self.assertRaisesRegex(ValueError, "token limit"):
            self.client(handler, provider="anthropic", response_format="json_schema").generate_structured("test", SCHEMA)
        self.assertEqual(requests[0]["thinking"], {"type": "adaptive"})
        self.assertEqual(requests[0]["output_config"]["format"]["schema"], SCHEMA)
        with self.assertRaisesRegex(ValueError, "above 1024"):
            self.client(handler, provider="anthropic", thinking="enabled").generate_structured("test", SCHEMA, max_new_tokens=1024)
        self.assertEqual(len(requests), 1)

    def test_invalid_responses_never_become_actions(self):
        truncated = completion()
        truncated["choices"][0]["finish_reason"] = "length"
        for data in (completion('{"action":"run_command"}'), completion('{}'), completion('[]'),
                     completion('```json\n{}\n```'), completion(refusal="declined"), truncated,
                     {"choices": []}, {"choices": [{"message": "bad"}]},
                     {"choices": [{"message": {"content": '{"action":"retrieve"}'}}]},
                     {"choices": [{"finish_reason": [], "message": {"content": '{}'}}]}):
            with self.subTest(data=data):
                model = self.client(lambda request: httpx.Response(200, json=data))
                with self.assertRaises(ValueError):
                    model.generate_structured("test", SCHEMA)

    def test_http_failures_do_not_echo_keys_or_retry(self):
        for code in (400, 401, 403, 404, 429, 500, 302):
            calls = []

            def handler(request):
                calls.append(request)
                return httpx.Response(code, text="provider echoed test-secret")

            with self.subTest(code=code):
                with self.assertRaises(RuntimeError) as caught:
                    self.client(handler).generate_structured("test", SCHEMA)
                self.assertIn(str(code), str(caught.exception))
                self.assertNotIn("test-secret", str(caught.exception))
                self.assertEqual(len(calls), 1)

    def test_cancellation_aborts_pending_http_request(self):
        cancelled, started, stopped = threading.Event(), threading.Event(), threading.Event()

        async def handler(request):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        def cancel():
            started.wait(2)
            cancelled.set()

        worker = threading.Thread(target=cancel)
        worker.start()
        before = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.client(handler).generate_structured("test", SCHEMA, cancel_event=cancelled)
        worker.join(2)
        self.assertLess(time.monotonic() - before, 2)
        self.assertTrue(stopped.is_set())

    def test_configuration_errors_and_precancel_do_not_make_requests(self):
        for invalid in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                self.client(lambda request: self.fail("Unexpected request")).generate_structured(
                    "test", SCHEMA, max_new_tokens=invalid)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(RuntimeError):
            self.client(lambda request: self.fail("Unexpected request")).generate_structured(
                "test", SCHEMA, cancel_event=cancelled)
        for kwargs in ({"model": "", "api_key": "test"}, {"model": "test", "api_key": ""},
                       {"model": "test", "api_key": "test", "base_url": "https://secret@host/v1"}):
            with self.assertRaises(ValueError):
                APIModelClient(**kwargs)

    def test_connection_errors_are_actionable_and_do_not_expose_credentials(self):
        for error in (httpx.ReadTimeout("test-secret"), httpx.ConnectError("test-secret")):
            def handler(request):
                raise error

            with self.assertRaises(RuntimeError) as caught:
                self.client(handler).generate_structured("test", SCHEMA)
            self.assertNotIn("test-secret", str(caught.exception))


class StartupModelTests(unittest.TestCase):
    def args(self, **kwargs):
        return Namespace(**{**dict(model=None, hf_model=None, device=None, api_model=None,
                                  api_base_url=None, api_token_field=None, api_format=None), **kwargs})

    def test_local_default_does_not_require_api_credentials(self):
        from src.model_provider import configured_model
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configured_model().model_name, "Qwen/Qwen3-1.7B")
            with patch("src.web.__main__.sys.stdin.isatty", return_value=False), redirect_stdout(io.StringIO()):
                configure_model(self.args())
            self.assertEqual(os.environ["WEB_MODEL"], "local")

    def test_interactive_api_choice_and_hidden_key_input(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch("src.web.__main__.sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=["2", "chosen-model"]), \
                patch("src.web.__main__.getpass", return_value="test-secret"), redirect_stdout(output):
            configure_model(self.args())
            self.assertEqual(os.environ["WEB_MODEL"], "openai")
            self.assertEqual(os.environ["LLM_API_MODEL"], "chosen-model")
            self.assertEqual(os.environ["LLM_API_KEY"], "test-secret")
        self.assertIn("OpenAI - chosen-model", output.getvalue())
        self.assertNotIn("test-secret", output.getvalue())

    def test_flags_select_api_without_loading_the_local_model(self):
        from src.model_provider import configured_model
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-secret"}, clear=True), \
                patch("src.web.__main__.sys.stdin.isatty", return_value=False), \
                patch("src.local_model.HuggingFaceModelClient", side_effect=AssertionError("Local model loaded")), \
                redirect_stdout(io.StringIO()):
            configure_model(self.args(model="api", api_model="chosen-model", api_base_url="https://example.test/v1"))
            self.assertIsInstance(configured_model(), APIModelClient)
            self.assertEqual(configured_model().model_name, "chosen-model")

    def test_anthropic_selection_uses_its_own_key_and_endpoint(self):
        from src.model_provider import configured_model
        env = {"WEB_MODEL": "anthropic", "ANTHROPIC_API_KEY": "anthropic-test",
               "OPENAI_API_KEY": "openai-test", "ANTHROPIC_MODEL": "claude-test"}
        with patch.dict(os.environ, env, clear=True):
            model = configured_model()
        self.assertEqual(model.provider, "anthropic")
        self.assertEqual(model.api_key, "anthropic-test")
        self.assertEqual(model.base_url, "https://api.anthropic.com/v1")
        self.assertEqual(model.model_name, "claude-test")

    def test_explicit_api_model_does_not_need_an_environment_model_id(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-secret"}, clear=True):
            model = APIModelClient.from_environment("anthropic", model="chosen-model")
        self.assertEqual(model.model_name, "chosen-model")

    def test_invalid_or_incomplete_provider_fails_before_startup(self):
        from src.model_provider import configured_model
        for env in ({"WEB_MODEL": "typo"}, {"WEB_MODEL": "api"},
                    {"WEB_MODEL": "api", "LLM_API_MODEL": "chosen-model"}):
            with patch.dict(os.environ, env, clear=True), self.assertRaises(ValueError):
                configured_model()
        with patch.dict(os.environ, {"WEB_MODEL": "none"}, clear=True):
            self.assertIsNone(configured_model())


if __name__ == "__main__":
    unittest.main()
