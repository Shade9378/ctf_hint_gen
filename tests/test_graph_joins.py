import copy
import unittest

from jsonschema import Draft202012Validator, ValidationError

from src.common.milestones import incoming_edges, normalize_model
from src.common.model_json import GRAPH_SCHEMA, NODE_SCHEMA
from src.components.llm.milestone_gen import LLMMilestoneGenerator
from src.components.rule_based.milestone_matcher import MilestoneMatcher
from src.systems.rule_based import RuleBasedSystem
from tests.test_architecture import event, graph, hints


def branch_graph(mode=None):
    nodes = [
        {"id": "password", "goal": "Recover password", "output_evidence": "password recovered", "successors": ["decrypt"], "hints": hints()},
        {"id": "key", "goal": "Recover key", "output_evidence": "key recovered", "successors": ["decrypt"], "hints": hints()},
        {"id": "decrypt", "goal": "Decrypt artifact", "output_evidence": "decrypted artifact", "successors": ["flag"], "hints": hints()},
        {"id": "flag", "goal": "Read flag", "output_evidence": r"CTF\{[^}]+\}", "successors": [], "hints": hints()},
    ]
    if mode is not None:
        nodes[2]["join_mode"] = mode
    return {"challenge_id": "join-test", "success_evidence": r"CTF\{[^}]+\}", "milestones": nodes}


class GraphJoinTests(unittest.TestCase):
    def test_default_all_requires_both_branches_and_fresh_result_evidence(self):
        matcher = MilestoneMatcher(branch_graph())
        self.assertEqual(matcher.progress_model["milestones"][2]["join_mode"], "all")
        trace = [event("password recovered"), event("decrypted artifact"), event("key recovered")]
        state = matcher.match(trace)
        self.assertFalse(state["milestones"][2]["reached"])
        self.assertEqual(state["next_milestone"]["id"], "decrypt")
        self.assertFalse(matcher.match(trace + [event("CTF{secret}")])["solved"])
        self.assertTrue(matcher.match(trace + [event("decrypted artifact"), event("CTF{secret}")])["solved"])

    def test_explicit_all_accepts_either_order_of_required_branches(self):
        for outputs in (("password recovered", "key recovered"), ("key recovered", "password recovered")):
            matcher = MilestoneMatcher(branch_graph("all"))
            self.assertTrue(matcher.match([event(text) for text in (*outputs, "decrypted artifact", "CTF{secret}")])["solved"])

    def test_any_accepts_either_single_alternative(self):
        for output in ("password recovered", "key recovered"):
            matcher = MilestoneMatcher(branch_graph("any"))
            self.assertTrue(matcher.match([event(output), event("decrypted artifact"), event("CTF{secret}")])["solved"])
        self.assertFalse(MilestoneMatcher(branch_graph("any")).match([event("decrypted artifact CTF{secret}")])["solved"])

    def test_schema_omits_redundant_lists_and_allows_omitted_join_mode(self):
        model = branch_graph()
        model["challenge_name"] = "Join test"
        Draft202012Validator(GRAPH_SCHEMA).validate(model)
        self.assertNotIn("prerequisites", NODE_SCHEMA["properties"])
        self.assertNotIn("join_mode", NODE_SCHEMA["required"])
        model["milestones"][2]["join_mode"] = "invalid"
        with self.assertRaises(ValidationError):
            Draft202012Validator(GRAPH_SCHEMA).validate(model)
        with self.assertRaisesRegex(ValueError, "join_mode"):
            normalize_model(model)

    def test_legacy_graphs_migrate_without_mutating_or_retaining_parent_lists(self):
        for parents_only in (False, True):
            old = graph()
            if parents_only:
                for node in old["milestones"]:
                    node.pop("successors")
            before = copy.deepcopy(old)
            result = normalize_model(old)
            self.assertEqual(old, before)
            self.assertEqual(incoming_edges(result["milestones"])["inspect"], ["start"])
            self.assertEqual(result["schema_version"], 3)
            for node in result["milestones"]:
                self.assertNotIn("prerequisites", node)
                self.assertNotIn("prerequisite_mode", node)
                self.assertEqual(node["join_mode"], "any")
        system = RuleBasedSystem(progress_model=graph())
        self.assertNotIn("prerequisites", system.progress_model["milestones"][0])

    def test_extension_cannot_turn_an_all_join_into_an_extra_requirement(self):
        previous = normalize_model(graph())
        previous["milestones"][-1]["join_mode"] = "all"
        candidate = copy.deepcopy(previous)
        candidate["milestones"][0]["successors"].append("alternative")
        candidate["milestones"].append({"id": "alternative", "goal": "Other method",
            "output_evidence": "other result", "successors": ["flag"], "hints": hints()})
        candidate = normalize_model(candidate)
        with self.assertRaisesRegex(ValueError, "any join mode"):
            LLMMilestoneGenerator._validate_extension(previous, candidate)
        previous["milestones"][-1]["join_mode"] = "any"
        candidate["milestones"][-2]["join_mode"] = "any"
        LLMMilestoneGenerator._validate_extension(previous, candidate)

    def test_extension_cannot_block_an_existing_any_root(self):
        previous = normalize_model(graph())
        candidate = copy.deepcopy(previous)
        candidate["milestones"].append({"id": "new_root", "goal": "New preparation",
            "output_evidence": "new preparation done", "successors": ["start"], "hints": hints()})
        candidate = normalize_model(candidate)
        original_trace = [event("artifact"), event("key found"), event("CTF{secret}")]
        self.assertTrue(MilestoneMatcher(previous).match(original_trace)["solved"])
        self.assertFalse(MilestoneMatcher(candidate).match(original_trace)["solved"])
        with self.assertRaisesRegex(ValueError, "existing root"):
            LLMMilestoneGenerator._validate_extension(previous, candidate)
