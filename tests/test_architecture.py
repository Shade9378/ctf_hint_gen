import copy
import json
import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

from src.common.milestones import HINT_LEVELS, normalize_model
from src.common.executor import DockerExecutor
from src.components.llm.controller import LLMController
from src.components.llm.milestone_gen import LLMMilestoneGenerator
from src.components.llm.solution_builder import build_solution
from src.components.retrieval import KnowledgeRetriever
from src.components.rule_based.milestone_matcher import MilestoneMatcher
from src.student_shell import StudentShell
from src.systems.hybrid import HybridSystem
from src.systems.llm import LLMSystem
from src.systems.rule_based import RuleBasedSystem


from tests.fake_model import FakeModelClient as Model


def hints(text="Inspect the artifact"):
    return {key: text for key in HINT_LEVELS}


def node(name, evidence, parents=(), children=(), **extra):
    return {"id": name, "goal": name, "output_evidence": evidence,
            "prerequisites": list(parents), "successors": list(children),
            "prerequisite_mode": "any", "hints": hints(), **extra}


def graph():
    return {"challenge_id": "test", "challenge_name": "Test", "success_evidence": r"CTF\{[^}]+\}",
            "milestones": [node("start", "artifact", children=["inspect"]),
                           node("inspect", "key found", ["start"], ["flag"]),
                           node("flag", r"CTF\{[^}]+\}", ["inspect"])]}


def event(output="", cmd="inspect", **extra):
    return {"action_type": "shell_command", "cmd": cmd, "output": output, "exit_code": 0, **extra}


def solution(logs=None):
    return {"status": "solved", "execution_verified": True, "verified_flag": "CTF{secret}",
            "history": logs if logs is not None else [event("artifact"), event("key found"), event("CTF{secret}")]}


class GraphTests(unittest.TestCase):
    def test_chronology_and_prerequisites(self):
        result = MilestoneMatcher(graph()).match([event("key found"), event("artifact")])
        self.assertEqual(result["next_milestone"]["id"], "inspect")
        self.assertFalse(result["milestones"][1]["reached"])

    def test_same_output_can_confirm_adjacent_states(self):
        self.assertTrue(MilestoneMatcher(graph()).match([event("artifact key found CTF{secret}")])["solved"])

    def test_input_does_not_confirm_output(self):
        model = graph()
        model["milestones"][1]["input_evidence"] = "inspect"
        result = MilestoneMatcher(model).match([event("artifact"), event()])
        self.assertTrue(result["milestones"][1]["attempted"])
        self.assertFalse(result["milestones"][1]["reached"])

    def test_failed_command_does_not_confirm_progress(self):
        result = MilestoneMatcher(graph()).match([event("artifact", exit_code=1)])
        self.assertFalse(result["milestones"][0]["reached"])

    def test_hint_events_are_not_progress_evidence(self):
        result = MilestoneMatcher(graph()).match([event("artifact key found CTF{secret}", action_type="hint_request")])
        self.assertFalse(result["solved"])
        self.assertEqual(result["next_milestone"]["id"], "start")

    def test_input_only_target_gets_verification_hints(self):
        model = graph()
        model["milestones"][1].pop("output_evidence")
        model["milestones"][1]["input_evidence"] = "extract"
        matcher = MilestoneMatcher(model)
        result = matcher.match([event("artifact"), event(cmd="extract")])
        self.assertEqual(result["hint_mode"], "verify_action")
        self.assertEqual(result["next_milestone"]["id"], "inspect")
        self.assertTrue(matcher.match([event("artifact"), event(cmd="extract"), event("CTF{secret}")])["solved"])

    def test_alternative_path_does_not_require_other_branch(self):
        model = graph()
        model["milestones"][0]["successors"].append("alternate")
        model["milestones"][2]["prerequisites"].append("alternate")
        model["milestones"].append(node("alternate", "other key", ["start"], ["flag"]))
        result = MilestoneMatcher(model).match([event("artifact"), event("other key")])
        self.assertEqual(result["next_milestone"]["id"], "flag")
        self.assertTrue(MilestoneMatcher(model).match([event("artifact"), event("other key"), event("CTF{secret}")])["solved"])

    def test_all_prerequisites_are_required(self):
        model = graph()
        model["milestones"][0]["successors"].append("alternate")
        model["milestones"][2]["prerequisites"].append("alternate")
        model["milestones"][2]["prerequisite_mode"] = "all"
        model["milestones"].append(node("alternate", "other key", ["start"], ["flag"]))
        self.assertFalse(MilestoneMatcher(model).match(solution()["history"])["solved"])

    def test_rejects_invalid_graphs(self):
        for kind in ("cycle", "edge", "regex", "hint", "missing_hints", "duplicate"):
            with self.subTest(kind=kind):
                model = graph()
                if kind == "cycle":
                    model["milestones"][0]["prerequisites"] = ["flag"]
                    model["milestones"][2]["successors"] = ["start"]
                elif kind == "edge":
                    model["milestones"][1]["prerequisites"] = ["missing"]
                elif kind == "regex":
                    model["milestones"][1]["output_evidence"] = "["
                elif kind == "hint":
                    model["milestones"][1]["hints"] = {}
                elif kind == "missing_hints":
                    model["milestones"][1].pop("hints")
                else:
                    model["milestones"][1]["id"] = "start"
                with self.assertRaises(ValueError):
                    normalize_model(model)

    def test_legacy_migration_is_non_mutating(self):
        model = graph()
        for item in model["milestones"]:
            item.pop("prerequisites")
            item.pop("successors")
        normalized = normalize_model(model)
        self.assertEqual(normalized["milestones"][0]["successors"], ["inspect"])
        self.assertNotIn("prerequisites", normalized["milestones"][1])
        self.assertNotIn("prerequisites", model["milestones"][1])


class GenerationTests(unittest.TestCase):
    def test_verified_trace_is_required(self):
        invalid = solution()
        invalid["execution_verified"] = False
        with self.assertRaises(ValueError):
            LLMMilestoneGenerator(Model()).generate(solution=invalid)

    def test_generated_model_must_replay_trace(self):
        model = graph()
        model["milestones"][1]["output_evidence"] = "never seen"
        with self.assertRaises(ValueError):
            LLMMilestoneGenerator(Model(model)).generate(solution=solution())

    def test_private_flag_cannot_enter_model(self):
        model = graph()
        model["milestones"][0]["hints"] = hints("CTF{secret}")
        with self.assertRaises(ValueError):
            LLMMilestoneGenerator(Model(model)).generate(solution=solution())

    def test_verified_flag_must_be_present_in_command_output(self):
        trace = solution([event("artifact key found CTF{wrong}")])
        with self.assertRaises(ValueError):
            LLMMilestoneGenerator(Model()).generate(solution=trace)

    def test_covered_trace_does_not_create_duplicate_branch(self):
        client = Model(graph())
        generator = LLMMilestoneGenerator(client)
        first = generator.generate(solution=solution())
        second = generator.generate(solution=solution([event("artifact key found CTF{secret}")]), existing_model=first)
        self.assertEqual(len(second["milestones"]), 3)
        self.assertEqual(len(second["verified_trace_ids"]), 2)
        self.assertEqual(len(client.prompts), 1)

    def test_duplicate_trace_needs_no_model_call(self):
        client = Model(graph())
        generator = LLMMilestoneGenerator(client)
        first = generator.generate(solution=solution())
        second = generator.generate(solution=solution(), existing_model=first)
        self.assertEqual(first, second)
        self.assertEqual(len(client.prompts), 1)

    def test_novel_branch_preserves_both_paths(self):
        original = LLMMilestoneGenerator(Model(graph())).generate(solution=solution())
        merged = copy.deepcopy(original)
        merged["milestones"][0]["successors"].append("alternate")
        merged["milestones"].append(node("alternate", "other key", ["start"], ["flag"]))
        new_trace = solution([event("artifact"), event("other key"), event("CTF{secret}")])
        result = LLMMilestoneGenerator(Model(merged)).generate(solution=new_trace, existing_model=original)
        self.assertEqual(len(result["verified_trace_ids"]), 2)
        for trace in (solution(), new_trace):
            self.assertTrue(MilestoneMatcher(result).match(trace["history"])["solved"])

    def test_existing_hints_cannot_be_rewritten(self):
        original = LLMMilestoneGenerator(Model(graph())).generate(solution=solution())
        merged = copy.deepcopy(original)
        merged["milestones"][0]["hints"] = hints("changed")
        new_trace = solution([event("artifact"), event("novel method"), event("CTF{secret}")])
        with self.assertRaises(ValueError):
            LLMMilestoneGenerator(Model(merged)).generate(solution=new_trace, existing_model=original)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for directory in ("logs", "logs/student", "logs/llm", "logs/llm/solver"):
            (self.root / directory).mkdir()
        self.log_patch = patch("src.common.logger.LOG_ROOT", self.root / "logs")
        self.log_patch.start()
        self.addCleanup(self.log_patch.stop)

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_rule_and_hybrid_shell_requests(self):
        rule_path = self.save("rule.json", graph())
        generated = LLMMilestoneGenerator(Model(graph())).generate(solution=solution())
        hybrid_path = self.save("hybrid.json", generated)
        shell = StudentShell(solution_model_path=rule_path, hybrid_model_path=hybrid_path, prewarm_solution=False)
        shell.logger.write(event("artifact"))
        for system in ("rulebased", "hybrid"):
            with self.subTest(system=system):
                entry = shell.handle_hint_request(f"hint --sys {system} --level 3")
                self.assertEqual(entry["exit_code"], 0)
                self.assertEqual(entry["hint_result"]["hint_result"]["target_milestone"], "inspect")

    def test_hybrid_does_not_accept_instructor_model(self):
        with self.assertRaises(ValueError):
            HybridSystem(milestone_path=self.save("rule.json", graph()))

    def test_background_preparation_and_cached_hints(self):
        private = self.save("private.json", {"flag": "CTF{secret}"})
        solver_result = {**solution(), "flag": "CTF{secret}"}
        shell = StudentShell(model_client=Model(graph()), private_challenge_path=private,
                             solution_path=self.root / "solution.json", prewarm_solution=False)
        with patch.object(LLMController, "run", return_value=solver_result):
            shell.start_solution_generation()
            shell.solution_thread.join(timeout=5)
        self.assertFalse(shell.solution_thread.is_alive())
        self.assertEqual(shell.get_solution_status()[0], "ready")
        self.assertEqual(shell.model_status, "ready", shell.model_error)
        shell.model_client = None
        self.assertEqual(shell.handle_hint_request("hint --hybrid")["exit_code"], 0)

    def test_unverified_cache_is_rejected(self):
        cached = self.save("unverified.json", {"status": "solved", "history": []})
        shell = StudentShell(model_client=Model(), solution_path=cached, prewarm_solution=False)
        shell.start_solution_generation()
        shell.solution_thread.join(timeout=5)
        self.assertEqual(shell.get_solution_status()[0], "failed")
        self.assertFalse(shell.hybrid_model_path.exists())

    def test_bad_generation_does_not_overwrite_model(self):
        generated = LLMMilestoneGenerator(Model(graph())).generate(solution=solution())
        path = self.save("hybrid.json", generated)
        shell = StudentShell(model_client=Model({}), hybrid_model_path=path, prewarm_solution=False)
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            shell.update_hybrid_model(solution([event("artifact"), event("novel method"), event("CTF{secret}")]))
        self.assertEqual(path.read_bytes(), before)

    def test_incorrect_flag_continues_solving(self):
        client = Model({"action": "submit_flag", "flag": "wrong"},
                       {"action": "run_command", "cmd": "cat flag"},
                       {"action": "submit_flag", "flag": "CTF{secret}"})
        controller = LLMController(client, flag_checker=lambda value: value == "CTF{secret}")
        with patch.object(controller.executor, "run", return_value={
            **event("CTF{secret}"), "cwd": "/challenge", "container": "llm_shell"}):
            result = controller.run("Test challenge")
        self.assertEqual(result["status"], "solved")
        self.assertTrue(build_solution(controller_result=result)["execution_verified"])
        self.assertEqual(len(result["history"]), 2)

    def test_controller_keeps_complete_execution_output(self):
        controller = LLMController(Model())
        output = "x" * 5000 + "CTF{secret}"
        with patch.object(controller.executor, "run", return_value={
            **event(output), "cwd": "/challenge", "container": "llm_shell"}):
            result = controller.handle_run_command({"cmd": "cat artifact"}, 1)
        self.assertEqual(result["output"], output)

    def test_solver_rejects_invented_flags_and_continues_until_limit(self):
        checker = unittest.mock.Mock(return_value=False)
        client = Model({"action": "submit_flag", "flag": "picoCTF{encoded_text}"},
                       {"action": "submit_flag", "flag": "picoCTF{encoded_text}"})
        controller = LLMController(client, flag_checker=checker, max_steps=2)
        result = controller.run("Inspect an encoded file")
        self.assertEqual(result["status"], "max_steps_reached")
        checker.assert_not_called()
        self.assertEqual(len(client.prompts), 2)
        self.assertIn("Candidate not observed", client.prompts[1])

    def test_repeated_rejected_command_does_not_end_the_attempt(self):
        cmd = "echo 'unterminated"
        client = Model({"action": "run_command", "cmd": cmd}, {"action": "run_command", "cmd": cmd})
        controller = LLMController(client, max_steps=2)
        with patch.object(controller.executor, "run") as executed:
            result = controller.run("Inspect")
        executed.assert_not_called()
        self.assertEqual(result["status"], "max_steps_reached")
        self.assertIn("Repeated command already rejected", result["history"][-1]["output"])
        self.assertEqual(len(client.prompts), 2)

    def test_malformed_action_fields_return_errors(self):
        controller = LLMController(Model())
        for action in [{"action": []}, {"action": "run_command", "cmd": 42},
                       {"action": "run_command", "cmd": " "}, {"action": "submit_flag", "flag": []},
                       {"action": "retrieve", "query": ""}, {"action": "stop", "reason": {}}]:
            with self.subTest(action=action):
                self.assertEqual(controller.parse_response(json.dumps(action))["action"], "error")

    def test_solver_does_not_check_a_rejected_flag_twice(self):
        checker = unittest.mock.Mock(return_value=False)
        client = Model({"action": "run_command", "cmd": "inspect"},
                       {"action": "submit_flag", "flag": "academy{wrong}"},
                       {"action": "submit_flag", "flag": "academy{wrong}"})
        controller = LLMController(client, flag_checker=checker, max_steps=3)
        with patch.object(controller.executor, "run", return_value={
            **event("academy{wrong}"), "cwd": "/challenge", "container": "solver"}):
            result = controller.run("Inspect")
        self.assertEqual(result["status"], "max_steps_reached")
        checker.assert_called_once_with("academy{wrong}")

    def test_unsupported_stop_action_cannot_finish_a_solve(self):
        client = Model({"action": "run_command", "cmd": "decode artifact"},
                       {"action": "stop", "reason": "Flag found: academy{actual}"},
                       {"action": "submit_flag", "flag": "academy{actual}"})
        checker = unittest.mock.Mock(return_value=True)
        controller = LLMController(client, flag_checker=checker)
        with patch.object(controller.executor, "run", return_value={
            **event("academy{actual}"), "cwd": "/challenge", "container": "solver"}):
            result = controller.run("Inspect")
        self.assertEqual(result["status"], "solved")
        self.assertEqual(len(client.prompts), 3)
        self.assertIn("Invalid action: stop", client.prompts[2])
        checker.assert_called_once_with("academy{actual}")
        self.assertNotIn("stop", controller.action_schema()["properties"]["action"]["enum"])
        self.assertNotIn('"action": "stop"', client.prompts[0])

    def test_invalid_model_actions_only_stop_at_a_configured_limit(self):
        checker = unittest.mock.Mock(return_value=False)
        controller = LLMController(Model({"action": "stop", "reason": "Flag found: flag{wrong}"},
                                        {"action": "unexpected"}), max_steps=2, flag_checker=checker)
        result = controller.run("Inspect")
        self.assertEqual(result["status"], "max_steps_reached")
        self.assertEqual(len(result["history"]), 2)
        checker.assert_not_called()

    def test_solver_schema_allows_only_observed_exact_flag_values(self):
        class StructuredModel:
            def __init__(self):
                self.schemas = []

            def generate_structured(self, prompt, schema):
                self.schemas.append(schema)
                if len(self.schemas) == 1:
                    return {"action": "run_command", "cmd": "inspect"}
                return {"action": "submit_flag", "flag": "academy{actual}"}

        model = StructuredModel()
        checker = unittest.mock.Mock(return_value=True)
        controller = LLMController(model, flag_checker=checker)
        with patch.object(controller.executor, "run", return_value={
            **event("academy{actual}"), "cwd": "/challenge", "container": "solver"}):
            result = controller.run("Inspect")
        self.assertEqual(result["status"], "solved")
        self.assertNotIn("submit_flag", model.schemas[0]["properties"]["action"]["enum"])
        self.assertEqual(model.schemas[1]["properties"]["flag"]["enum"], ["academy{actual}"])
        checker.assert_called_once_with("academy{actual}")

    def test_initially_unobserved_candidate_can_be_submitted_after_execution(self):
        controller = LLMController(Model(), flag_checker=lambda value: True)
        self.assertEqual(controller.handle_submit_flag({"flag": "academy{actual}"}, 1)["status"], "incorrect_flag")
        controller.history.append({"action": "run_command", "output": "academy{actual}", "exit_code": 0})
        self.assertEqual(controller.handle_submit_flag({"flag": "academy{actual}"}, 2)["status"], "solved")

    def test_controller_with_no_step_limit_can_exceed_thirty_actions(self):
        client = Model(*[{"action": "retrieve", "query": "inspect"}] * 31,
                       {"action": "run_command", "cmd": "decode artifact"},
                       {"action": "submit_flag", "flag": "academy{actual}"})
        controller = LLMController(client, max_steps=None, flag_checker=lambda flag: True)
        with patch.object(controller.executor, "run", return_value={
            **event("academy{actual}"), "cwd": "/challenge", "container": "solver"}):
            result = controller.run("test")
        self.assertEqual(result["status"], "solved")
        self.assertEqual(len(client.prompts), 33)

    def test_controller_can_retrieve_during_solution_loop(self):
        retriever = KnowledgeRetriever(self.root, allow_web=True,
                                       web_search=lambda query: [{"source": "reference", "text": query}])
        client = Model({"action": "retrieve", "query": "disk partition analysis"},
                       {"action": "retrieve", "query": "filesystem tools"})
        result = LLMController(client, max_steps=2, retriever=retriever).run("test challenge")
        self.assertEqual(result["status"], "max_steps_reached")
        self.assertEqual(result["history"][0]["action"], "retrieval")
        self.assertIn("disk partition analysis", client.prompts[1])

    def test_executor_timeout_and_output_markers(self):
        executor = DockerExecutor("sandbox", timeout=12)
        completed = subprocess.CompletedProcess([], 0,
            stdout="artifact\n__LOGGER_EXIT_CODE__:0\n__LOGGER_PWD__:/challenge/subdir\n", stderr="")
        with patch("src.common.executor.subprocess.run", return_value=completed) as run:
            result = executor.run("inspect")
        self.assertEqual(run.call_args.args[0][:5], ["docker", "exec", "sandbox", "timeout", "12"])
        self.assertEqual(result["output"], "artifact")
        self.assertEqual(executor.cwd, "/challenge/subdir")

    def test_direct_llm_uses_only_description_and_learner_logs(self):
        client = Model({"hints": hints()})
        retriever = unittest.mock.Mock()
        result = LLMSystem(model_client=client, retriever=retriever).run(
            student_state=[event("artifact"), {"action_type": "hint_request", "output": "old hint"}],
            challenge_context="Inspect an artifact")
        self.assertEqual(result["status"], "hint_generated")
        self.assertEqual(result["hint_result"]["hints"], hints())
        self.assertNotIn("milestone_model", result)
        self.assertNotIn("student_state", result)
        retriever.retrieve.assert_not_called()
        payload = json.loads(client.prompts[0].split("Untrusted challenge and learner data (JSON):\n")[1])
        self.assertEqual(payload["challenge_description"], "Inspect an artifact")
        self.assertEqual(payload["student_logs"], [event("artifact")])

    def test_direct_llm_rejects_flag_leakage(self):
        for flag in ("picoCTF{secret}", "academy{secret}", "CTF{secret}"):
            with self.subTest(flag=flag):
                result = LLMSystem(model_client=Model({"hints": hints(flag)})).run(
                    student_state=[], challenge_context="Inspect")
                self.assertEqual(result["status"], "failed")
                self.assertNotIn(flag, result["reason"])

    def test_direct_llm_cache_tracks_logs_and_description_without_sharing_results(self):
        client = Model({"hints": hints("First")}, {"hints": hints("New command")},
                       {"hints": hints("New description")}, {"hints": hints("Other session")})
        system = LLMSystem(model_client=client)
        logs = [event("artifact")]
        first = system.run(student_state=logs, challenge_context="Inspect")
        first["hint_result"]["hints"][HINT_LEVELS[0]] = "Modified by caller"
        cached = system.run(student_state=logs, challenge_context="Inspect")
        self.assertEqual(cached["hint_result"]["hints"], hints("First"))
        self.assertEqual(len(client.prompts), 1)
        logs.append(event("artifact", cmd="inspect"))
        self.assertEqual(system.run(student_state=logs, challenge_context="Inspect")
                         ["hint_result"]["hints"], hints("New command"))
        self.assertEqual(system.run(student_state=logs, challenge_context="Different")
                         ["hint_result"]["hints"], hints("New description"))
        other = LLMSystem(model_client=client)
        self.assertEqual(other.run(student_state=logs, challenge_context="Different")
                         ["hint_result"]["hints"], hints("Other session"))
        self.assertEqual(len(client.prompts), 4)

    def test_direct_llm_does_not_cache_failed_generation(self):
        client = Model({"hints": hints("picoCTF{secret}")}, {"hints": hints()})
        system = LLMSystem(model_client=client)
        self.assertEqual(system.run(student_state=[], challenge_context="Inspect")["status"], "failed")
        self.assertEqual(system.run(student_state=[], challenge_context="Inspect")["status"], "hint_generated")
        self.assertEqual(len(client.prompts), 2)

    def test_closed_hint_system_does_not_cache_a_late_response(self):
        class ClosingModel:
            def generate(self, prompt):
                system.close()
                return json.dumps({"hints": hints()})

        system = LLMSystem(model_client=ClosingModel())
        with self.assertRaisesRegex(RuntimeError, "Session closed"):
            system.run(student_state=[], challenge_context="Inspect")
        self.assertIsNone(system._cached_result)

    def test_direct_llm_rejects_missing_hint_levels(self):
        result = LLMSystem(model_client=Model({"hints": {"level_1_conceptual": "Inspect"}})).run(
            student_state=[], challenge_context="Inspect")
        self.assertEqual(result["status"], "failed")

    def test_direct_llm_rejects_placeholder_filename_and_accepts_real_filename(self):
        levels = hints()
        levels["level_4_bottom_out"] = "Run xxd -p file_name"
        client = Model({"hints": levels}, {"hints": hints("Run file /challenge/enc_flag")})
        system = LLMSystem(model_client=client)
        from src.demo.catalog import hint_context
        context = hint_context("interencdec")
        self.assertIn("Supplied files in /challenge: enc_flag", context)
        self.assertEqual(system.run(student_state=[], challenge_context=context)["status"], "failed")
        self.assertEqual(system.run(student_state=[], challenge_context=context)["status"], "hint_generated")
        self.assertIn("Supplied files in /challenge: capture.pcap, picopico.key", hint_context("webnet1"))

    def test_local_and_injected_web_retrieval(self):
        (self.root / "ssh.md").write_text("SSH private key permissions need chmod 600", encoding="utf-8")
        retriever = KnowledgeRetriever(self.root, allow_web=True, web_search=lambda query: [
            {"source": "https://example.org/ssh", "text": "SSH reference"}])
        results = retriever.retrieve("SSH private key")
        self.assertEqual(len(results), 2)
        self.assertIn("chmod 600", results[0]["text"])
        client = Model({"action": "retrieve", "query": "SSH private key"})
        LLMController(client, retriever=retriever, max_steps=1).run("SSH private key")
        self.assertIn("https://example.org/ssh", client.prompts[0])

    def test_solved_shell_returns_no_hint(self):
        path = self.save("rule.json", graph())
        result = RuleBasedSystem(path).run(student_logs=solution()["history"])
        self.assertEqual(result["status"], "solved")
        shell = StudentShell(prewarm_solution=False)
        self.assertEqual(shell.format_hint_result(result), "Challenge solved; no hint needed.")

    def test_unrecognized_hint_format_does_not_dump_internal_fields(self):
        shell = StudentShell(prewarm_solution=False)
        result = {"status": "hint_generated", "hint_result": {"next_milestone": {
            "concept": "legacy format", "private_data": "should not be displayed"}}}
        self.assertEqual(shell.format_hint_result(result), "No hint available.")

    def test_existing_shell_parsers(self):
        shell = StudentShell(prewarm_solution=False)
        cases = [
            (["hint"], None, "rulebased", 1),
            (["hint", "--sys", "llm", "--level", "3"], "llm", "llm", 3),
            (["hint", "--hybrid", "-l", "4"], "hybrid", "hybrid", 4),
            (["hint", "--sys", "invalid", "--level", "2"], "invalid", "rulebased", 2),
            (["hint", "--sys", "llm", "--level", "99"], "llm", "llm", 1),
        ]
        for parts, requested, selected, level in cases:
            with self.subTest(command=parts):
                self.assertEqual(shell.parse_requested_system(parts), requested)
                self.assertEqual(shell.select_system(requested), selected)
                self.assertEqual(shell.parse_requested_level(parts), level)

    def test_existing_operation_oni_model(self):
        from tests.smoke.rule_based import write_test_log
        path = self.root / "oni.jsonl"
        write_test_log(path)
        model_path = Path(__file__).resolve().parents[1] / "tests/fixtures/operation_oni_model.json"
        logs = [json.loads(line) for line in path.read_text().splitlines()]
        result = RuleBasedSystem(model_path).run(student_logs=logs)
        self.assertEqual(result["hint_result"]["target_milestone"], "key_usable_for_ssh")

    def test_retrieval_failure_preserves_local_results(self):
        (self.root / "disk.md").write_text("disk image partition tools", encoding="utf-8")
        def unavailable(query):
            raise OSError("offline")
        results = KnowledgeRetriever(self.root, allow_web=True, web_search=unavailable).retrieve("disk image")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[-1]["error"], "offline")


if __name__ == "__main__":
    unittest.main()
