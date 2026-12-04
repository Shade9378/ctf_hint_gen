import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.web.analytics import Visits
from src.web.app import Workspaces, create_app
from src.demo.runtime import rule_model


class WebTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.visits = Visits()
        self.manager = Workspaces(limit=2, idle_seconds=30)
        self.stopped = []
        self.sequence = 0
        prepared = Path(self.directory.name) / "prepared"
        prepared.mkdir()
        (prepared / "checker.json").write_text("{}")
        (prepared / "rule_model.json").write_text(json.dumps(rule_model("information")))

        def start(cid, role, **options):
            self.sequence += 1
            return {"id": str(self.sequence), "challenge_id": cid,
                    "container": "test-" + str(self.sequence) if options.get("with_student", True) else None,
                    "target": None}

        for target, value in [
            ("src.web.app.start", start),
            ("src.web.app.launch_instance", lambda session: session.update(target="target-" + session["id"])),
            ("src.web.app.stop_instance", lambda session: session.update(target=None)),
            ("src.web.app.start_student", lambda session: session.update(container="test-" + session["id"])),
            ("src.web.app.stop", self.stopped.append),
            ("src.web.app.check_answer", lambda cid, candidate: candidate == "picoCTF{test_value}"),
            ("src.web.app.challenge_dir", lambda cid: prepared),
            ("src.common.logger.LOG_ROOT", Path(self.directory.name) / "logs"),
        ]:
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(manager=self.manager, visits=self.visits))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def start(self):
        response = self.client.post("/api/sessions", json={"challenge_id": "information"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["token"]

    def headers(self, token):
        return {"Authorization": "Bearer " + token}

    def test_token_limit_defaults_validation_and_session_isolation(self):
        first = self.start()
        self.assertEqual(self.manager.items[first].max_output_tokens, 8192)
        second = self.client.post("/api/sessions", json={
            "challenge_id": "information", "max_output_tokens": 16384}).json()["token"]
        for invalid in (0, -1, 1.5, True, "8192"):
            response = self.client.post("/api/session/settings", headers=self.headers(first),
                                        json={"max_output_tokens": invalid})
            self.assertEqual(response.status_code, 422, response.text)
        response = self.client.post("/api/session/settings", headers=self.headers(first),
                                    json={"max_output_tokens": 4096})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.manager.items[first].max_output_tokens, 4096)
        self.assertEqual(self.manager.items[second].max_output_tokens, 16384)
        self.assertEqual(self.client.post("/api/session/settings", json={"max_output_tokens": 1}).status_code, 401)
        self.manager.items[first].hybrid_status = "generating"
        self.assertEqual(self.client.post("/api/session/settings", headers=self.headers(first),
                                         json={"max_output_tokens": 2048}).status_code, 409)
        self.assertEqual(self.manager.items[first].max_output_tokens, 4096)

    def test_token_limit_reaches_both_model_modes_without_mutating_shared_model(self):
        from src.web.inspection import SessionModel

        class Model:
            supports_output_limit = True
            max_new_tokens = 8192

            def generate_structured(self, prompt, schema, *, max_new_tokens):
                return {"limit": max_new_tokens}

        model = Model()
        first, second = self.start(), self.start()
        self.manager.items[first].max_output_tokens = 2048
        self.manager.items[second].max_output_tokens = 12000
        for observe in (False, True):
            for token, expected in ((first, 2048), (second, 12000), (first, 2048)):
                wrapped = SessionModel(model, self.manager.items[token], observe=observe)
                self.assertEqual(wrapped.generate_structured("test", {}), {"limit": expected})
        self.assertEqual(model.max_new_tokens, 8192)

    def test_remote_instance_launch_is_independent_of_opening_the_workspace(self):
        response = self.client.post("/api/sessions", json={"challenge_id": "operation_oni", "open_workspace": False})
        self.assertEqual(response.status_code, 201, response.text)
        created = response.json()
        headers = self.headers(created["token"])
        self.assertFalse(created["workspace_open"])
        self.assertFalse(created["instance"]["running"])
        self.assertNotIn("host", created["instance"])
        self.assertEqual(self.client.post("/api/session/command", headers=headers, json={"command": "ls"}).status_code, 409)
        launched = self.client.post("/api/session/instance", headers=headers).json()
        self.assertEqual(launched["instance"]["host"], "oni-target")
        restored = self.client.get("/api/session", headers=headers).json()
        self.assertTrue(restored["instance"]["running"])
        self.assertFalse(restored["workspace_open"])
        opened = self.client.post("/api/session/workspace", headers=headers).json()
        self.assertTrue(opened["workspace_open"])
        stopped = self.client.delete("/api/session/instance", headers=headers).json()
        self.assertFalse(stopped["instance"]["running"])
        self.assertTrue(self.client.get("/api/session", headers=headers).json()["workspace_open"])
        self.assertEqual(self.client.post("/api/session/instance").status_code, 401)
        other = self.start()
        self.assertEqual(self.client.post("/api/session/instance", headers=self.headers(other)).status_code, 409)

    def test_entry_request_counts_once_across_wake_retries(self):
        body = {"event_id": "page-load-00000001"}
        for _ in range(3):
            response = self.client.post("/api/visit", json=body)
            self.assertEqual(response.json(), {"status": "ok", "visits": 1, "active_players": 0})
        self.client.post("/api/visit", json={"event_id": "page-load-00000002"})
        self.assertEqual(self.client.get("/api/stats").json()["visits"], 2)
        self.assertEqual(Visits().count(), 0)

    def test_inspection_keeps_full_unredacted_event_payloads_and_history(self):
        from src.web.inspection import append_event
        from tests.test_architecture import hints
        token = self.start()
        workspace = self.manager.items[token]
        payload = {"event": "response", "prompt": "x" * 20000 + " /home/backend/path picoCTF{actual}",
                   "verified_flag": "picoCTF{actual}", "flag_sha256": "digest",
                   "response": {"hints": hints("Actual hint text")}}
        append_event(workspace, "llm", payload)
        for index in range(105):
            append_event(workspace, "llm", {"event": "request", "index": index})
        payload["response"]["hints"].clear()
        result = self.client.get("/api/session/panels?system=llm", headers=self.headers(token)).json()
        self.assertEqual(len(result["events"]), 106)
        first = result["events"][0]
        self.assertEqual(first["prompt"], payload["prompt"])
        self.assertEqual(first["verified_flag"], "picoCTF{actual}")
        self.assertEqual(first["flag_sha256"], "digest")
        self.assertEqual(first["response"]["hints"], hints("Actual hint text"))

    def test_active_players_expire_and_heartbeat_does_not_extend_workspace_idle(self):
        token = self.start()
        item = self.manager.items[token]
        item.last_seen = time.monotonic() - 61
        item.touched = time.monotonic() - 31
        self.assertEqual(self.client.get("/api/stats").json()["active_players"], 0)
        result = self.client.post("/api/session/heartbeat", headers=self.headers(token))
        self.assertEqual(result.json()["active_players"], 1)
        self.manager.reap()
        self.assertNotIn(token, self.manager.items)
        self.assertEqual(len(self.stopped), 1)
        self.assertEqual(self.client.post("/api/session/heartbeat", headers=self.headers(token)).status_code, 401)

    def test_session_cleanup_continues_after_failure_and_retries(self):
        token = self.start()
        workspace = self.manager.items[token]
        workspace.solvers.append({"id": "solver", "container": "solver"})
        with patch("src.web.app.stop", side_effect=[RuntimeError("temporary Docker failure"), None, None]) as stopped:
            with self.assertLogs("src.web.app", level="ERROR"):
                self.client.delete("/api/session", headers=self.headers(token))
            self.assertEqual(stopped.call_count, 2)
            self.assertNotIn(token, self.manager.items)
            self.assertEqual(len(self.manager.cleanup_pending), 1)
            self.manager.reap()
            self.assertEqual(stopped.call_count, 3)
            self.assertEqual(self.manager.cleanup_pending, [])

    def test_late_log_event_cannot_repopulate_a_closed_session(self):
        import threading
        from src.web.inspection import append_event
        token = self.start()
        workspace = self.manager.items[token]
        reached = threading.Event()

        def timestamp():
            reached.set()
            return "2026-12-03T00:00:00+00:00"

        with patch("src.web.inspection.timestamp", side_effect=timestamp):
            with workspace.panel_lock:
                worker = threading.Thread(target=append_event, args=(workspace, "hybrid", {"event": "response"}))
                worker.start()
                self.assertTrue(reached.wait(1))
                workspace.cancelled.set()
                workspace.panel_logs["hybrid"].clear()
            worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(workspace.panel_logs["hybrid"], [])

    def test_capability_tokens_isolate_workspace_activity_and_cleanup(self):
        first, second = self.start(), self.start()
        self.assertNotEqual(first, second)
        self.assertEqual(self.client.post("/api/session/flag", json={"flag": "x"}).status_code, 401)
        self.assertEqual(self.client.get("/api/session", headers=self.headers("guess")).status_code, 401)
        self.client.post("/api/session/flag", headers=self.headers(first), json={"flag": "picoCTF{test_value}"})
        self.assertTrue(self.client.get("/api/session", headers=self.headers(first)).json()["solved"])
        self.assertFalse(self.client.get("/api/session", headers=self.headers(second)).json()["solved"])
        self.assertEqual(self.client.delete("/api/session", headers=self.headers(first)).status_code, 204)
        self.assertEqual(len(self.stopped), 1)
        self.assertIn(second, self.manager.items)

    def test_hints_use_existing_system_and_never_return_backend_models(self):
        token = self.start()
        result = self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "rulebased", "level": 1})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["output"])
        for field in ["hint_result", "solution", "student_log_path", "container", "progress_model_path"]:
            self.assertNotIn(field, result.json())
        self.assertEqual(self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm", "level": 1}).status_code, 409)
        self.assertEqual(self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "rulebased", "level": 5}).status_code, 422)

    def test_terminal_commands_flow_through_student_shell_and_restore(self):
        token = self.start()
        shell = self.manager.items[token].shell
        with patch.object(shell.shell, "run", return_value={"cmd": "ls", "output": "cat.jpg", "exit_code": 0, "cwd": "/challenge", "container": "private-name"}):
            result = self.client.post("/api/session/command", headers=self.headers(token), json={"command": "ls"})
        self.assertEqual(result.json()["output"], "cat.jpg")
        self.assertNotIn("private-name", result.text)
        restored = self.client.get("/api/session", headers=self.headers(token)).json()
        self.assertEqual(restored["transcript"][0]["cmd"], "ls")
        result = self.client.post("/api/session/command", headers=self.headers(token), json={"command": "submit picoCTF{test_value}"})
        self.assertTrue(result.json()["accepted"])

    def test_progressive_hint_count_tracks_live_session_and_resets_on_progress(self):
        token = self.start()
        headers = self.headers(token)
        for level in range(1, 5):
            result = self.client.post("/api/session/hint", headers=headers, json={"system": "rulebased"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["hint_level"], level)
            self.assertEqual(result.json()["guidance"]["rulebased"]["remaining"], 4 - level)
        restored = self.client.get("/api/session", headers=headers).json()
        self.assertEqual(restored["guidance"]["rulebased"]["remaining"], 0)
        self.assertEqual(self.client.post("/api/session/hint", headers=headers, json={"system": "rulebased"}).status_code, 409)
        shell = self.manager.items[token].shell
        with patch.object(shell.shell, "run", return_value={"cmd": "file cat.jpg", "output": "cat.jpg: JPEG image data", "exit_code": 0, "cwd": "/challenge", "container": "test"}):
            result = self.client.post("/api/session/command", headers=headers, json={"command": "file cat.jpg"})
        self.assertEqual(result.json()["guidance"]["rulebased"]["remaining"], 4)
        result = self.client.post("/api/session/hint", headers=headers, json={"system": "rulebased"})
        self.assertEqual(result.json()["hint_level"], 1)

    def test_reset_hint_system_restores_levels_and_clears_only_its_transcript(self):
        first, second = self.start(), self.start()
        for token in (first, second):
            self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "rulebased"})
        result = self.client.post("/api/session/hint/reset", headers=self.headers(first), json={"system": "rulebased"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["guidance"]["rulebased"]["remaining"], 4)
        restored = self.client.get("/api/session", headers=self.headers(first)).json()
        self.assertFalse(any(item["action_type"] == "hint_request" for item in restored["transcript"]))
        other = self.client.get("/api/session", headers=self.headers(second)).json()
        self.assertEqual(other["guidance"]["rulebased"]["remaining"], 3)
        result = self.client.post("/api/session/hint", headers=self.headers(first), json={"system": "rulebased"})
        self.assertEqual(result.json()["hint_level"], 1)
        self.assertEqual(result.json()["guidance"]["rulebased"]["remaining"], 3)

    def test_session_logs_and_counters_do_not_create_files(self):
        token = self.start()
        self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "rulebased"})
        self.assertIsNone(self.manager.items[token].shell.logger.log_path)
        self.assertFalse((Path(self.directory.name) / "logs").exists())
        with self.manager.items[token].lock:
            self.assertEqual(self.client.delete("/api/session", headers=self.headers(token)).status_code, 204)
        self.assertNotIn(token, self.manager.items)
        self.assertEqual(self.client.get("/api/session", headers=self.headers(token)).status_code, 401)

    def test_inspection_events_always_receive_valid_capture_times(self):
        from datetime import datetime
        from src.web.inspection import append_event
        token = self.start()
        for value in [None, "", "not a timestamp"]:
            append_event(self.manager.items[token], "llm", {"event": "request", "time": value})
        events = self.client.get("/api/session/panels?system=llm", headers=self.headers(token)).json()["events"]
        self.assertEqual(len(events), 3)
        for event in events:
            self.assertIsNotNone(datetime.fromisoformat(event["time"]).tzinfo)

    def test_rule_panel_reports_observed_progress_and_evidence(self):
        token = self.start()
        shell = self.manager.items[token].shell
        with patch.object(shell.shell, "run", return_value={"cmd": "file cat.jpg", "output": "cat.jpg: JPEG image data", "exit_code": 0, "cwd": "/challenge", "container": "test"}):
            self.client.post("/api/session/command", headers=self.headers(token), json={"command": "file cat.jpg"})
        result = self.client.get("/api/session/panels?system=rulebased", headers=self.headers(token)).json()
        self.assertEqual(result["progress"]["current"]["id"], "m1")
        self.assertTrue(any("JPEG" in item["text"] for item in result["progress"]["evidence"]))
        self.assertTrue(result["progress"]["next"])
        plan = result["progress"]["completion_plan"]
        self.assertEqual(plan["next_milestone"], "m2_input")
        self.assertEqual(plan["remaining_action_count"], 2)
        self.assertTrue(any(item["id"] == "m2_input" and item["recommended"] for item in result["progress"]["next"]))
        self.assertNotIn("hints", result["progress"])

    def test_hybrid_hint_without_a_generated_model_is_not_counted_as_success(self):
        token = self.start()
        response = self.client.post("/api/session/command", headers=self.headers(token),
                                    json={"command": "hint --hybrid"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["exit_code"], 1)
        self.assertEqual(self.manager.items[token].hint_usage, {})

    def test_direct_llm_returns_four_hints_without_a_milestone_model(self):
        from tests.test_architecture import hints
        class StructuredModel:
            def generate_structured(self, prompt, schema):
                self.prompt, self.schema = prompt, schema
                return {"hints": hints()}
        model = StructuredModel()
        self.manager.model = model
        token = self.start()
        result = self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"})
        self.assertEqual(result.json()["exit_code"], 0, result.text)
        self.assertEqual(set(model.schema["properties"]), {"hints"})
        self.assertEqual(set(model.schema["properties"]["hints"]["properties"]), set(hints()))
        self.assertNotIn("retrieved_knowledge", model.prompt)
        self.assertIn("Supplied files in /challenge: cat.jpg", model.prompt)
        self.assertEqual(result.json()["guidance"]["llm"]["remaining"], 3)
        result = self.client.get("/api/session/panels?system=llm", headers=self.headers(token)).json()
        self.assertTrue(any(event["event"] == "request" for event in result["events"]))
        self.assertTrue(any(event["event"] == "response" for event in result["events"]))
        self.assertFalse(any(event["event"].startswith("retrieval") for event in result["events"]))
        self.client.post("/api/session/hint/reset", headers=self.headers(token), json={"system": "rulebased"})
        self.assertEqual(self.client.get("/api/session/panels?system=llm", headers=self.headers(token)).json()["events"], [])

    def test_both_api_providers_work_through_web_hints_and_verified_hybrid_generation(self):
        import httpx
        from types import SimpleNamespace
        from src.api_model import APIModelClient
        from src.common.milestones import DEFAULT_FLAG_PATTERN
        from tests.test_architecture import hints

        for provider in ("openai", "anthropic"):
            requests = []
            replies = iter([{"hints": hints()}, {"action": "run_command", "cmd": "cat artifact"},
                            {"action": "submit_flag", "flag": "picoCTF{test_value}"},
                            {"challenge_id": "information", "challenge_name": "Information",
                             "success_evidence": DEFAULT_FLAG_PATTERN, "milestones": [
                                 {"id": "attempt", "goal": "Inspect artifact", "input_evidence": "cat artifact",
                                  "successors": ["m1"], "hints": hints(),
                                  "verification_hints": hints("Check that the artifact was actually read")},
                                 {"id": "m1", "goal": "Inspect artifact", "output_evidence": "artifact",
                                  "successors": ["m2"], "join_mode": "any", "hints": hints()},
                                 {"id": "m2", "goal": "Recover candidate", "output_evidence": DEFAULT_FLAG_PATTERN,
                                  "successors": [], "join_mode": "any", "hints": hints()}]}])

            def handler(request):
                requests.append(json.loads(request.content))
                answer = json.dumps(next(replies))
                if provider == "anthropic":
                    data = {"stop_reason": "end_turn", "content": [{"type": "text", "text": answer}]}
                else:
                    data = {"choices": [{"finish_reason": "stop", "message": {"content": answer}}]}
                return httpx.Response(200, json=data)

            with self.subTest(provider=provider):
                self.manager.model = APIModelClient(model="test", api_key="test-secret", provider=provider,
                    transport=httpx.MockTransport(handler))
                token = self.start()
                workspace = self.manager.items[token]
                workspace.max_output_tokens = 4096
                workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])
                result = self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"})
                self.assertEqual(result.json()["exit_code"], 0, result.text)
                output = {"cmd": "cat artifact", "output": "artifact picoCTF{test_value}", "exit_code": 0,
                          "cwd": "/challenge", "container": "solver"}
                with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}), \
                        patch("src.web.inspection.stop"), patch("src.web.inspection.check_answer", return_value=True), \
                        patch("src.components.llm.controller.DockerExecutor.run", return_value=output):
                    response = self.client.post("/api/session/hybrid/generate", headers=self.headers(token),
                        json={"max_steps": 3, "max_loops": 1, "max_time_seconds": 10})
                    self.assertEqual(response.status_code, 202)
                    for _ in range(200):
                        result = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token))
                        if result.json()["status"] != "generating":
                            break
                        time.sleep(.01)
                self.assertEqual(result.json()["status"], "ready", result.text)
                self.assertEqual(len(requests), 4)
                field = "max_tokens" if provider == "anthropic" else "max_completion_tokens"
                self.assertTrue(all(request[field] == 4096 for request in requests))
                self.assertEqual(self.client.delete("/api/session", headers=self.headers(token)).status_code, 204)

    def test_hybrid_panel_runs_a_verified_solver_then_generates_in_memory(self):
        from tests.fake_model import FakeModelClient
        from tests.test_architecture import graph
        from types import SimpleNamespace
        self.manager.model = FakeModelClient(
            *[{"action": "retrieve", "query": "Try a different method"}] * 22,
            {"action": "run_command", "cmd": "cat artifact"},
            {"action": "submit_flag", "flag": "CTF{secret}"}, graph())
        token = self.start()
        workspace = self.manager.items[token]
        workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])
        output = {"cmd": "cat artifact", "output": "artifact key found CTF{secret}", "exit_code": 0, "cwd": "/challenge", "container": "solver"}
        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}), patch(
            "src.web.inspection.stop"), patch("src.web.inspection.check_answer", return_value=True), patch(
            "src.components.llm.controller.DockerExecutor.run", return_value=output):
            result = self.client.post("/api/session/hybrid/generate", headers=self.headers(token), json={"max_steps": 2})
            self.assertEqual(result.status_code, 202)
            for _ in range(200):
                result = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token))
                if result.json()["status"] != "generating":
                    break
                time.sleep(.01)
        self.assertEqual(result.json()["status"], "ready", result.text)
        self.assertEqual(result.json()["max_steps"], 2)
        for key in ("max_loops", "max_time_seconds"):
            self.assertIsNone(result.json()[key])
        self.assertIsNotNone(workspace.shell.hybrid_system)
        self.assertIsNone(workspace.shell.hybrid_model_path)
        self.assertIn("CTF{secret}", result.text)
        self.assertTrue(any(item.get("event") == "solution_verified" for item in result.json()["events"]))
        self.assertFalse(any(item.get("action_type") == "llm_response" for item in result.json()["events"]))
        self.assertTrue(any(item.get("event") == "attempt_start" and item.get("solve_attempt") == 12
                            for item in result.json()["events"]))
        workspace.shell.logger.event(action_type="shell_command", cmd="inspect", output="artifact", exit_code=0)
        progress = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()["progress"]
        self.assertEqual(progress["current"]["id"], "start")
        self.assertEqual(progress["evidence"][0]["text"], "artifact")
        self.assertEqual(progress["next"][0]["id"], "inspect")
        self.client.post("/api/session/hint/reset", headers=self.headers(token), json={"system": "hybrid"})
        self.assertEqual(self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()["events"], [])

    def test_direct_llm_formats_the_requested_hint_level(self):
        from tests.fake_model import FakeModelClient
        from src.common.milestones import HINT_LEVELS
        levels = {key: f"Hint level {index}" for index, key in enumerate(HINT_LEVELS, 1)}
        self.manager.model = FakeModelClient({"hints": levels}, {"hints": levels})
        token = self.start()
        for index in range(1, 5):
            result = self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"})
            self.assertEqual(result.json()["output"], f"Hint level {index}")
            self.assertEqual(result.json()["guidance"]["llm"]["remaining"], 4 - index)
        self.assertEqual(len(self.manager.model.prompts), 1)
        self.client.post("/api/session/hint/reset", headers=self.headers(token), json={"system": "llm"})
        self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"})
        self.assertEqual(len(self.manager.model.prompts), 1)
        with patch("src.common.executor.DockerExecutor.run", return_value={
            "cmd": "file cat.jpg", "output": "JPEG image", "exit_code": 0,
            "cwd": "/challenge", "container": "test"}):
            result = self.client.post("/api/session/command", headers=self.headers(token),
                                      json={"command": "file cat.jpg"})
        self.assertEqual(result.json()["guidance"]["llm"]["remaining"], 4)
        self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"})
        self.assertEqual(len(self.manager.model.prompts), 2)

    def test_reasoning_is_logged_separately_from_the_final_hint_json(self):
        from tests.test_architecture import hints

        class ReasoningModel:
            supports_reasoning_observer = True

            def generate_structured(self, prompt, schema, *, observer):
                observer({"event": "reasoning", "reasoning_content": "Inspect the learner's current progress."})
                return {"hints": hints()}

        self.manager.model = ReasoningModel()
        token = self.start()
        result = self.client.post("/api/session/hint", headers=self.headers(token), json={"system": "llm"}).json()
        self.assertEqual(result["exit_code"], 0)
        panel = self.client.get("/api/session/panels?system=llm", headers=self.headers(token)).json()
        events = panel["events"]
        self.assertTrue(any(e.get("event") == "reasoning" and e["reasoning_content"] for e in events))
        response = next(e["response"] for e in events if e.get("event") == "response")
        self.assertEqual(response, {"hints": hints()})
        self.assertNotIn("Inspect the learner", result["output"])

    def test_solve_attempts_and_step_limits_are_independent(self):
        from tests.fake_model import FakeModelClient
        from types import SimpleNamespace
        self.manager.model = FakeModelClient(*[{"action": "run_command", "cmd": "file cat.jpg"}] * 2)
        token = self.start()
        self.manager.items[token].shell.retriever = SimpleNamespace(retrieve=lambda query: [])
        output = {"cmd": "file cat.jpg", "output": "JPEG", "exit_code": 0, "cwd": "/challenge", "container": "solver"}
        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}) as started, patch(
            "src.web.inspection.stop"), patch("src.components.llm.controller.DockerExecutor.run", return_value=output) as executed:
            result = self.client.post("/api/session/hybrid/generate", headers=self.headers(token),
                json={"max_loops": 2, "max_steps": 1, "max_time_seconds": 10})
            self.assertEqual(result.status_code, 202)
            for _ in range(200):
                panel = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()
                if panel["status"] != "generating":
                    break
                time.sleep(.01)
        self.assertEqual(panel["status"], "failed")
        self.assertEqual(started.call_count, 2)
        self.assertEqual(executed.call_count, 2)
        self.assertEqual(len([event for event in panel["events"] if event.get("event") == "attempt_start"]), 2)
        self.assertTrue(all(event.get("time") and event.get("group") for event in panel["events"]))
        self.assertTrue(any(event["group"] == "error" for event in panel["events"]))

    def test_hybrid_saves_distinct_paths_and_requests_an_alternative(self):
        from tests.fake_model import FakeModelClient
        from tests.test_architecture import graph
        from types import SimpleNamespace
        client = FakeModelClient(
            {"action": "run_command", "cmd": "cat artifact"},
            {"action": "submit_flag", "flag": "CTF{secret}"}, graph(),
            {"action": "run_command", "cmd": "cat artifact"},
            {"action": "submit_flag", "flag": "CTF{secret}"},
            {"action": "run_command", "cmd": "python inspect.py"},
            {"action": "submit_flag", "flag": "CTF{secret}"})
        self.manager.model = client
        token = self.start()
        workspace = self.manager.items[token]
        workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])

        def executed(cmd):
            return {"cmd": cmd, "output": "artifact key found CTF{secret}", "exit_code": 0,
                    "cwd": "/challenge", "container": "solver"}

        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}), patch(
            "src.web.inspection.stop"), patch("src.web.inspection.check_answer", return_value=True), patch(
            "src.components.llm.controller.DockerExecutor.run", side_effect=executed):
            self.client.post("/api/session/hybrid/generate", headers=self.headers(token),
                             json={"solution_paths": 2, "max_loops": 3})
            for _ in range(200):
                panel = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()
                if panel["status"] != "generating":
                    break
                time.sleep(.01)
        self.assertEqual(panel["status"], "ready", panel)
        self.assertEqual(panel["verified_solutions"], 2)
        self.assertEqual(panel["solution_paths"], 2)
        self.assertEqual(len(workspace.verified_solutions), 2)
        self.assertTrue(any(e.get("event") == "duplicate_path_rejected" for e in panel["events"]))
        self.assertTrue(any(e.get("event") == "generation_completed" and e["target_reached"] for e in panel["events"]))
        alternative_prompt = client.prompts[3]
        self.assertIn("Find a DIFFERENT solution path", alternative_prompt)
        prior = alternative_prompt.split("Previously verified paths:")[1].split("Your recent command history:")[0]
        self.assertIn("cat artifact", prior)
        self.assertNotIn("CTF{secret}", prior)
        self.assertIn("First clean the solution", client.prompts[2])
        self.client.delete("/api/session", headers=self.headers(token))
        self.assertEqual(workspace.verified_solutions, [])

    def test_hybrid_keeps_verified_path_when_model_generation_fails(self):
        from tests.fake_model import FakeModelClient
        from tests.test_architecture import graph
        from types import SimpleNamespace
        self.manager.model = FakeModelClient({"action": "run_command", "cmd": "cat artifact"},
            {"action": "submit_flag", "flag": "CTF{secret}"}, {}, graph())
        token = self.start()
        workspace = self.manager.items[token]
        workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])
        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}) as started, patch(
            "src.web.inspection.stop"), patch("src.web.inspection.check_answer", return_value=True), patch(
            "src.components.llm.controller.DockerExecutor.run", return_value={"cmd": "cat artifact",
            "output": "artifact key found CTF{secret}", "exit_code": 0, "cwd": "/challenge", "container": "solver"}):
            for expected in ("failed", "ready"):
                self.client.post("/api/session/hybrid/generate", headers=self.headers(token), json={"max_loops": 1})
                for _ in range(200):
                    panel = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()
                    if panel["status"] != "generating":
                        break
                    time.sleep(.01)
                self.assertEqual(panel["status"], expected, panel)
                self.assertEqual(len(workspace.verified_solutions), 1)
            self.assertEqual(started.call_count, 1)

    def test_generation_time_limit_cancels_inference_and_cleans_solver(self):
        from types import SimpleNamespace
        class SlowModel:
            supports_cancellation = True
            def generate_structured(self, prompt, schema, *, cancel_event):
                while not cancel_event.is_set():
                    time.sleep(.01)
                raise RuntimeError("cancelled")
        self.manager.model = SlowModel()
        token = self.start()
        workspace = self.manager.items[token]
        workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])
        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}) as started, patch(
            "src.web.inspection.stop") as stopped:
            begun = time.monotonic()
            result = self.client.post("/api/session/hybrid/generate", headers=self.headers(token),
                json={"max_loops": 3, "max_steps": 5, "max_time_seconds": 1})
            self.assertEqual(result.status_code, 202)
            for _ in range(300):
                panel = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()
                if panel["status"] != "generating":
                    break
                time.sleep(.01)
            self.assertEqual(panel["status"], "failed")
            self.assertIn("time limit", panel["error"])
            self.assertLess(time.monotonic() - begun, 3)
            self.assertEqual(started.call_count, 1)
            self.assertTrue(stopped.called)
        self.assertEqual(workspace.solvers, [])

    def test_cancel_llm_interrupts_hint_without_closing_workspace(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        started = threading.Event()
        class SlowModel:
            supports_cancellation = True
            def generate_structured(self, prompt, schema, *, cancel_event):
                started.set()
                while not cancel_event.is_set():
                    time.sleep(.01)
                raise RuntimeError("cancelled")
        self.manager.model = SlowModel()
        token = self.start()
        workspace = self.manager.items[token]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.client.post, "/api/session/hint", headers=self.headers(token), json={"system": "llm"})
            try:
                self.assertTrue(started.wait(2))
                result = self.client.post("/api/session/cancel", headers=self.headers(token), json={"system": "llm"})
                self.assertEqual(result.status_code, 202)
                result = future.result(timeout=2)
                self.assertTrue(result.json()["cancelled"])
                self.assertEqual(result.json()["guidance"]["llm"]["remaining"], 4)
            finally:
                workspace.llm_cancel.set()
        self.assertFalse(workspace.llm_running)
        self.assertFalse(workspace.cancelled.is_set())
        self.assertEqual(self.client.get("/api/session", headers=self.headers(token)).status_code, 200)

    def test_cancel_hybrid_stops_solver_and_allows_another_attempt(self):
        import threading
        from types import SimpleNamespace
        from tests.fake_model import FakeModelClient
        started = threading.Event()
        class SlowModel:
            supports_cancellation = True
            def generate_structured(self, prompt, schema, *, cancel_event):
                started.set()
                while not cancel_event.is_set():
                    time.sleep(.01)
                raise RuntimeError("cancelled")
        self.manager.model = SlowModel()
        token = self.start()
        workspace = self.manager.items[token]
        workspace.shell.retriever = SimpleNamespace(retrieve=lambda query: [])
        with patch("src.web.inspection.start", return_value={"id": "solver", "container": "solver"}), patch("src.web.inspection.stop") as stopped:
            try:
                self.client.post("/api/session/hybrid/generate", headers=self.headers(token), json={})
                self.assertTrue(started.wait(2))
                result = self.client.post("/api/session/cancel", headers=self.headers(token), json={"system": "hybrid"})
                self.assertEqual(result.status_code, 202)
                for _ in range(200):
                    panel = self.client.get("/api/session/panels?system=hybrid", headers=self.headers(token)).json()
                    if panel["status"] != "generating":
                        break
                    time.sleep(.01)
                self.assertEqual(panel["status"], "cancelled")
                self.assertTrue(stopped.called)
                self.assertEqual(workspace.solvers, [])
                self.assertFalse(workspace.cancelled.is_set())
                previous_cancel = workspace.hybrid_cancel
                self.manager.model = FakeModelClient({"action": "retrieve", "query": "Inspect alternatives"})
                result = self.client.post("/api/session/hybrid/generate", headers=self.headers(token), json={"max_steps": 1, "max_loops": 1})
                self.assertEqual(result.status_code, 202)
                self.assertIsNot(workspace.hybrid_cancel, previous_cancel)
                self.assertFalse(workspace.hybrid_cancel.is_set())
                for _ in range(200):
                    if workspace.hybrid_status != "generating":
                        break
                    time.sleep(.01)
            finally:
                workspace.hybrid_cancel.set()

    def test_capacity_busy_and_origin_boundaries(self):
        token = self.start()
        workspace = self.manager.items[token]
        with workspace.lock:
            result = self.client.post("/api/session/flag", headers=self.headers(token), json={"flag": "x"})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(self.client.post("/api/session/heartbeat", headers=self.headers(token)).status_code, 200)
        self.start()
        self.assertEqual(self.client.post("/api/sessions", json={"challenge_id": "information"}).status_code, 503)
        self.assertEqual(self.client.post("/api/sessions", json={"challenge_id": "information"}, headers={"Origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/health", headers={"Host": "other.example"}).status_code, 400)

    def test_static_frontend_cannot_read_backend_files(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        for path in ["/src/web/app.py", "/.runtime/demo/challenges/information/solution.json", "/data/challenges/public/information/cat.jpg"]:
            self.assertEqual(self.client.get(path).status_code, 404)
        text = self.client.get("/api/challenges").text
        self.assertEqual(len(json.loads(text)["challenges"]), 9)
        self.assertNotIn("branching_lab", text)
        self.assertEqual(self.client.post("/api/sessions", json={"challenge_id": "branching_lab"}).status_code, 404)
        self.assertEqual(self.client.get("/tests/fixtures/branching_lab/model.json").status_code, 404)
        for private_field in ["source_dir", "flag_pattern", "flag_sha256", "verified_flag"]:
            self.assertNotIn(private_field, text)


if __name__ == "__main__":
    unittest.main()
