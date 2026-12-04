import copy
import re
import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator, ValidationError

from src.common.milestones import HINT_LEVELS, normalize_model, incoming_edges
from src.common.model_json import NODE_SCHEMA
from src.components.rule_based.milestone_matcher import MilestoneMatcher
from src.components.llm.milestone_gen import LLMMilestoneGenerator
from src.demo.catalog import challenges
from src.demo.milestone_evidence import ACTION_PATTERNS
from src.demo.reference_steps import reference_steps
from src.demo.runtime import rule_model
from src.systems.rule_based import RuleBasedSystem
from src.systems.hybrid import HybridSystem
from tests.test_architecture import event, graph, hints, node, solution
from tests.fake_model import FakeModelClient


class MilestoneContractTests(unittest.TestCase):
    def test_all_nine_authored_paths_pair_attempts_with_confirmed_states(self):
        for cid in challenges():
            model = rule_model(cid)
            steps = reference_steps(cid)
            incoming = incoming_edges(model["milestones"])
            self.assertEqual(len(model["milestones"]), 2 * len(steps))
            for index, step in enumerate(steps):
                action, state = model["milestones"][2*index:2*index+2]
                self.assertTrue(re.search(ACTION_PATTERNS[cid][index], step["cmd"]), (cid, index))
                if index:
                    self.assertFalse(re.search(ACTION_PATTERNS[cid][index], steps[index-1]["cmd"]), (cid, index))
                self.assertIn("input_evidence", action)
                self.assertNotIn("output_evidence", action)
                self.assertEqual(set(action["verification_hints"]), set(HINT_LEVELS))
                self.assertEqual(incoming[state["id"]], [action["id"]])
                self.assertTrue(state["output_evidence"])
                self.assertEqual(incoming[action["id"]], [] if not index else [f"m{index}"])
            self.assertTrue(model["milestones"][-1]["is_success"])
            self.assertTrue(incoming[model["milestones"][-1]["id"]])
            self.assertTrue(all("prerequisites" not in item and "prerequisite_mode" not in item
                                for item in model["milestones"]))

    def test_failed_action_gets_verification_hints_without_confirming_output(self):
        model = rule_model("information")
        for exit_code in (0, 1):
            result = RuleBasedSystem(progress_model=model).run(student_logs=[event(cmd="file cat.jpg", exit_code=exit_code)])
            states = result["student_state"]["milestones"]
            self.assertTrue(states[0]["attempted"])
            self.assertFalse(states[0]["confirmed"])
            self.assertFalse(states[1]["reached"])
            self.assertEqual(result["student_state"]["hint_mode"], "verify_action")
            self.assertEqual(result["hint_result"]["hints"], model["milestones"][0]["verification_hints"])

    def test_confirmed_output_supplies_successor_guidance(self):
        model = rule_model("information")
        result = RuleBasedSystem(progress_model=model).run(student_logs=[event("cat.jpg: JPEG image data", "file cat.jpg")])
        self.assertEqual(result["hint_result"]["target_milestone"], "m2_input")
        self.assertEqual(result["hint_result"]["hint_milestone"], "m1")
        self.assertEqual(result["hint_result"]["hints"], model["milestones"][1]["hints"])

    def test_flag_output_cannot_skip_the_authored_path(self):
        for cid in challenges():
            result = MilestoneMatcher(rule_model(cid)).match([event("picoCTF{unverified}", "echo candidate")])
            self.assertFalse(result["solved"], cid)

    def test_schema_accepts_input_only_and_rejects_missing_evidence_or_checks(self):
        validator = Draft202012Validator(NODE_SCHEMA)
        action = node("attempt", "placeholder", children=["state"])
        action.pop("prerequisites")
        action["join_mode"] = action.pop("prerequisite_mode")
        action.pop("output_evidence")
        action["input_evidence"] = "inspect"
        action["verification_hints"] = hints("Check the observable result")
        validator.validate(action)
        invalid = copy.deepcopy(action)
        invalid.pop("verification_hints")
        with self.assertRaises(ValidationError):
            validator.validate(invalid)
        with self.assertRaises(ValidationError):
            validator.validate({key: value for key, value in action.items() if key != "input_evidence"})
        model = graph()
        model["milestones"][1].pop("output_evidence")
        model["milestones"][1]["input_evidence"] = "inspect"
        with self.assertRaisesRegex(ValueError, "verification hints"):
            normalize_model(model, require_graph=True)

    def test_hybrid_generator_preserves_verified_input_only_nodes(self):
        model = graph()
        action = model["milestones"][0]
        action.pop("output_evidence")
        action["input_evidence"] = "inspect"
        action["verification_hints"] = hints("Check the resulting artifact before continuing")
        generated = LLMMilestoneGenerator(FakeModelClient(model)).generate(solution=solution())
        self.assertNotIn("output_evidence", generated["milestones"][0])
        result = RuleBasedSystem(progress_model=generated).run(student_logs=[event("artifact")])
        self.assertEqual(result["student_state"]["hint_mode"], "verify_action")
        self.assertEqual(result["hint_result"]["hints"], action["verification_hints"])

    def test_old_hybrid_cache_requires_regeneration(self):
        model = graph()
        model["provenance"] = "execution_verified_llm"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hybrid.json"
            path.write_text(json.dumps(model))
            with self.assertRaisesRegex(ValueError, "Regenerate"):
                HybridSystem(milestone_path=path)
            generated = LLMMilestoneGenerator(FakeModelClient(graph())).generate(solution=solution())
            path.write_text(json.dumps(generated))
            self.assertEqual(HybridSystem(milestone_path=path).progress_model["hint_policy"],
                             "input_verification_output_successors")

    def test_offline_preparation_has_no_three_node_scaffold(self):
        import demo
        model = graph()
        model["milestones"] = [
            node("attempt", "unused", children=["result"]),
            node("result", model["success_evidence"], parents=["attempt"]),
        ]
        model["milestones"][0].pop("output_evidence")
        model["milestones"][0].update(input_evidence="inspect", verification_hints=hints())

        class StructuredModel:
            def generate_structured(self, prompt, schema):
                self.schema = schema
                self.prompt = prompt
                return model

        client = StructuredModel()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "solution.json").write_text(json.dumps(solution()))
            with patch("demo.challenge_dir", return_value=folder):
                generated = demo.prepare_hybrid("information", client)
        self.assertEqual(len(generated["milestones"]), 2)
        self.assertNotIn("prefixItems", client.schema["properties"]["milestones"])
        self.assertNotIn("Use three ordered milestones", client.prompt)


if __name__ == "__main__":
    unittest.main()
