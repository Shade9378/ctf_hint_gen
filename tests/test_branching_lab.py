import itertools
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.common.milestones import incoming_edges
from src.components.rule_based.milestone_matcher import MilestoneMatcher
from tests.branching_lab import ARTIFACT_DIR, CHALLENGE_ID, FILES, model, reference_steps
from src.demo.catalog import challenges, select
from src.systems.rule_based import RuleBasedSystem


class BranchingLabTests(unittest.TestCase):
    def workspace(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        for filename in FILES:
            shutil.copyfile(ARTIFACT_DIR / filename, path / filename)
        return path

    def run_step(self, directory, step):
        result = subprocess.run(["bash", "-lc", step["cmd"]], cwd=directory, capture_output=True,
                                text=True, errors="replace", timeout=15)
        return {"action_type": "shell_command", "cmd": step["cmd"],
                "output": result.stdout + result.stderr, "exit_code": result.returncode}

    def test_fixture_is_not_a_demo_challenge(self):
        self.assertEqual(len(challenges()), 9)
        self.assertNotIn(CHALLENGE_ID, challenges())
        with self.assertRaises(ValueError):
            select(CHALLENGE_ID)
        for filename in FILES:
            self.assertTrue((ARTIFACT_DIR / filename).is_file())

    def test_model_has_one_required_checkpoint_and_one_alternative_join(self):
        graph = model()
        nodes = {node["id"]: node for node in graph["milestones"]}
        parents = incoming_edges(graph["milestones"])
        self.assertEqual(nodes["assemble"]["join_mode"], "all")
        self.assertEqual(set(parents["assemble"]), {"relay_ready", "sensor_ready", "routing_ready"})
        self.assertEqual(nodes["routing_ready"]["join_mode"], "any")
        self.assertEqual(set(parents["routing_ready"]), {"routing_rotate", "routing_python"})
        self.assertTrue(all("prerequisites" not in node for node in nodes.values()))
        from jsonschema import Draft202012Validator
        from src.common.model_json import GRAPH_SCHEMA
        fields = set(GRAPH_SCHEMA["properties"]["milestones"]["items"]["properties"])
        structured = {key: graph[key] for key in ("challenge_id", "challenge_name", "success_evidence")}
        structured["milestones"] = [{key: value for key, value in item.items() if key in fields}
                                    for item in graph["milestones"]]
        Draft202012Validator(GRAPH_SCHEMA).validate(structured)

    def test_public_files_do_not_include_the_model_or_plaintext_flag(self):
        self.assertNotIn("branching_lab.json", FILES)
        for filename in FILES:
            content = (ARTIFACT_DIR / filename).read_bytes()
            self.assertNotIn(b"academy{", content, filename)

    def test_either_route_is_enough_and_doing_both_does_not_add_requirements(self):
        directory = self.workspace()
        staged = reference_steps(route="staged")
        trace = [self.run_step(directory, staged[0])]
        for route in ("staged", "python"):
            for step in reference_steps(route=route):
                if step["branch"] == "routing":
                    trace.append(self.run_step(directory, step))
            result = MilestoneMatcher(model()).match(trace)
            states = {state["id"]: state for state in result["milestones"]}
            self.assertTrue(states["routing_ready"]["confirmed"])
            self.assertNotIn("assemble", result["ready_milestones"])
        self.assertNotIn("routing_cli", result["completion_plan"]["remaining_actions"])
        self.assertNotIn("routing_python", result["completion_plan"]["remaining_actions"])

    def test_both_routes_work_in_all_six_orders_and_missing_branches_block(self):
        graph = model()
        matcher = MilestoneMatcher(graph)
        for route in ("staged", "python"):
            for order in itertools.permutations(("relay", "sensor", "routing")):
                with self.subTest(route=route, order=order):
                    directory = self.workspace()
                    steps = reference_steps(route=route, order=order)
                    trace = [self.run_step(directory, steps[0])]
                    completed = set()
                    for branch in order:
                        for step in (item for item in steps if item["branch"] == branch):
                            entry = self.run_step(directory, step)
                            self.assertEqual(entry["exit_code"], 0, entry)
                            trace.append(entry)
                        completed.add(branch)
                        state = matcher.match(trace)
                        reached = {item["id"]: item["reached"] for item in state["milestones"]}
                        self.assertTrue(reached[branch + "_ready"])
                        self.assertFalse(reached["checkpoint_ready"])
                        if len(completed) < 3:
                            self.assertNotIn("assemble", state["ready_milestones"])
                            blocked = self.run_step(directory, next(item for item in steps if item["branch"] == "checkpoint"))
                            self.assertNotEqual(blocked["exit_code"], 0)
                            self.assertIn("Checkpoint blocked", blocked["output"])
                            self.assertFalse((directory / "recovered.txt").exists())
                            trace.append(blocked)
                        else:
                            self.assertIn("assemble", state["ready_milestones"])
                    for step in (item for item in steps if item["branch"] in {"checkpoint", "finish"}):
                        entry = self.run_step(directory, step)
                        self.assertEqual(entry["exit_code"], 0, entry)
                        trace.append(entry)
                    self.assertTrue(matcher.match(trace)["solved"])
                    states = {item["id"]: item for item in matcher.match(trace)["milestones"]}
                    unused = "routing_python" if route == "staged" else "routing_cli"
                    self.assertFalse(states[unused]["reached"])
                    self.assertEqual((directory / "recovered.txt").read_text().strip(),
                                     "academy{required_branches_and_alternative_routes}")

    def test_checkpoint_rejects_each_missing_or_incorrect_fragment(self):
        for name in ("relay", "sensor", "routing"):
            for invalid in ("missing", "incorrect"):
                with self.subTest(name=name, invalid=invalid):
                    directory = self.workspace()
                    steps = reference_steps(route="python")
                    for step in (item for item in steps if item["branch"] in {"relay", "sensor", "routing"}):
                        self.assertEqual(self.run_step(directory, step)["exit_code"], 0)
                    path = directory / (name + ".json")
                    if invalid == "missing":
                        path.unlink()
                    else:
                        path.write_text(json.dumps({name + "_fragment": "wrong"}))
                    result = self.run_step(directory, next(item for item in steps if item["branch"] == "checkpoint"))
                    self.assertNotEqual(result["exit_code"], 0)
                    self.assertIn(name + ".json", result["output"])
                    self.assertFalse((directory / "recovered.txt").exists())

    def test_planner_selects_one_route_and_keeps_every_required_branch(self):
        graph = model()
        directory = self.workspace()
        start = self.run_step(directory, reference_steps()[0])
        result = MilestoneMatcher(graph).match([start])
        actions = result["completion_plan"]["remaining_actions"]
        self.assertIn("routing_python", actions)
        self.assertNotIn("routing_cli", actions)
        self.assertNotIn("routing_rotate", actions)
        self.assertTrue({"relay_extract", "relay_unpack", "sensor_order", "sensor_decode", "assemble", "read_result"} <= set(actions))
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 7)

    def test_attempt_without_result_gets_verification_not_checkpoint_access(self):
        graph = model()
        directory = self.workspace()
        steps = reference_steps()
        trace = [self.run_step(directory, steps[0]),
                 {"action_type": "shell_command", "cmd": steps[1]["cmd"], "output": "", "exit_code": 1}]
        result = RuleBasedSystem(progress_model=graph).run(student_logs=trace)
        self.assertEqual(result["student_state"]["hint_mode"], "verify_action")
        self.assertEqual(result["hint_result"]["target_milestone"], "relay_extract")
        self.assertNotIn("assemble", result["student_state"]["ready_milestones"])
