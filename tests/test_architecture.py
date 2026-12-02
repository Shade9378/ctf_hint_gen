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
        self.assertEqual(normalized["milestones"][1]["prerequisites"], ["start"])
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
        merged["milestones"][2]["prerequisites"].append("alternate")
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

    def test_controller_can_retrieve_during_solution_loop(self):
        retriever = KnowledgeRetriever(self.root, allow_web=True,
                                       web_search=lambda query: [{"source": "reference", "text": query}])
        client = Model({"action": "retrieve", "query": "disk partition analysis"},
                       {"action": "stop", "reason": "done"})
        result = LLMController(client, retriever=retriever).run("test challenge")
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

    def test_direct_llm_solved_response(self):
        response = {"milestone_model": graph(), "student_state": {
            "solved": True, "milestones": [{"id": n["id"], "status": "confirmed"} for n in graph()["milestones"]],
            "next_milestone": None}, "hint_result": {"target_milestone": None, "hints": {}}}
        result = LLMSystem(model_client=Model(response)).run(student_state=solution()["history"], challenge_context="test")
        self.assertEqual(result["status"], "solved")
        self.assertTrue(all(text == "" for text in result["hint_result"]["hints"].values()))

    def test_direct_llm_has_no_solution_dependency(self):
        response = {"milestone_model": graph(), "student_state": {
            "solved": False, "milestones": [{"id": "start", "status": "confirmed"},
                                               {"id": "inspect", "status": "unreached"},
                                               {"id": "flag", "status": "unreached"}],
            "next_milestone": "inspect"},
            "hint_result": {"target_milestone": "inspect", "hints": hints()}}
        client = Model(response)
        shell = StudentShell(model_client=client, prewarm_solution=False)
        shell.logger.write(event("artifact"))
        result = shell.run_hint_system(system_type="llm", hint_level=1)
        self.assertEqual(result["status"], "hint_generated")
        self.assertIn("construct a milestone DAG", client.prompts[0])

    def test_direct_llm_rejects_unknown_hint_target(self):
        response = {"milestone_model": graph(), "student_state": {
            "solved": False, "milestones": [], "next_milestone": "missing"},
            "hint_result": {"target_milestone": "missing", "hints": hints()}}
        result = LLMSystem(model_client=Model(response)).run(student_state=[], challenge_context="test")
        self.assertEqual(result["status"], "failed")

    def test_local_and_injected_web_retrieval(self):
        (self.root / "ssh.md").write_text("SSH private key permissions need chmod 600", encoding="utf-8")
        retriever = KnowledgeRetriever(self.root, allow_web=True, web_search=lambda query: [
            {"source": "https://example.org/ssh", "text": "SSH reference"}])
        results = retriever.retrieve("SSH private key")
        self.assertEqual(len(results), 2)
        self.assertIn("chmod 600", results[0]["text"])
        client = Model({"action": "stop", "reason": "test"})
        LLMController(client, retriever=retriever).run("SSH private key")
        self.assertIn("https://example.org/ssh", client.prompts[0])

    def test_solved_shell_returns_no_hint(self):
        path = self.save("rule.json", graph())
        result = RuleBasedSystem(path).run(student_logs=solution()["history"])
        self.assertEqual(result["status"], "solved")
        shell = StudentShell(prewarm_solution=False)
        self.assertEqual(shell.format_hint_result(result), "Challenge solved; no hint needed.")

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
