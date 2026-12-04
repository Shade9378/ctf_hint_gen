import unittest

from src.components.rule_based.milestone_matcher import MilestoneMatcher
from src.systems.rule_based import RuleBasedSystem
from tests.test_architecture import hints, event


class CompletionPlannerTests(unittest.TestCase):
    def model(self, nodes):
        return {"challenge_id": "planner", "success_evidence": r"CTF\{[^}]+\}", "milestones": nodes}

    def action(self, mid, successors, **extra):
        return {"id": mid, "goal": mid, "input_evidence": mid + " command",
                "successors": successors, "is_success": False, "hints": hints("Do " + mid),
                "verification_hints": hints("Verify " + mid), **extra}

    def state(self, mid, successors, **extra):
        return {"id": mid, "goal": mid, "output_evidence": mid + " observed",
                "successors": successors, "is_success": False, "hints": hints("Continue after " + mid), **extra}

    def flag(self, parents_mode="all"):
        return self.state("flag", [], output_evidence=r"CTF\{[^}]+\}", is_success=True, join_mode=parents_mode)

    def alternative_graph(self):
        return self.model([
            self.action("long1", ["long_state"]), self.state("long_state", ["long2"]),
            self.action("long2", ["long_state2"]), self.state("long_state2", ["long3"]),
            self.action("long3", ["flag"]), self.action("short", ["flag"]), self.flag("any"),
        ])

    def test_selects_fewer_actions_despite_long_branch_appearing_first(self):
        result = MilestoneMatcher(self.alternative_graph()).match([])
        self.assertEqual(result["next_milestone"]["id"], "short")
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 1)
        self.assertEqual(result["completion_plan"]["milestones"], ["short", "flag"])
        self.assertEqual(result["completion_plan"]["selection_reason"], "shortest_valid_completion")

    def test_continues_started_valid_route_before_switching_to_shorter_root(self):
        result = MilestoneMatcher(self.alternative_graph()).match([
            event("long_state observed", "long1 command")])
        self.assertEqual(result["next_milestone"]["id"], "long2")
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 2)
        self.assertEqual(result["completion_plan"]["selection_reason"], "continue_current_route")

    def test_verification_has_priority_over_an_unstarted_shortcut(self):
        result = MilestoneMatcher(self.alternative_graph()).match([event(cmd="long1 command", exit_code=1)])
        self.assertEqual(result["next_milestone"]["id"], "long1")
        self.assertEqual(result["hint_mode"], "verify_action")
        self.assertEqual(result["completion_plan"]["selection_reason"], "verify_action")

    def test_all_join_plan_contains_every_required_branch(self):
        model = self.model([
            self.action("password", ["password_state"]), self.state("password_state", ["decrypt"]),
            self.action("key", ["key_state"]), self.state("key_state", ["decrypt"]),
            self.action("decrypt", ["flag"]), self.flag(),
        ])
        result = MilestoneMatcher(model).match([])
        plan = result["completion_plan"]
        self.assertEqual(set(plan["remaining_actions"]), {"password", "key", "decrypt"})
        self.assertEqual(plan["remaining_action_count"], 3)
        self.assertLess(plan["milestones"].index("password_state"), plan["milestones"].index("decrypt"))
        self.assertLess(plan["milestones"].index("key_state"), plan["milestones"].index("decrypt"))
        result = MilestoneMatcher(model).match([event("password_state observed", "password command")])
        self.assertEqual(result["next_milestone"]["id"], "key")
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 2)

    def test_any_join_excludes_unneeded_alternative_work(self):
        model = self.model([
            self.action("password", ["password_state"]), self.state("password_state", ["decrypt"]),
            self.action("key", ["key_state"]), self.state("key_state", ["decrypt"]),
            self.action("decrypt", ["flag"], join_mode="any"), self.flag(),
        ])
        result = MilestoneMatcher(model).match([event("password_state observed", "password command")])
        self.assertEqual(result["next_milestone"]["id"], "decrypt")
        self.assertEqual(result["completion_plan"]["remaining_actions"], ["decrypt"])

    def test_shared_work_is_counted_once_when_choosing_an_all_completion(self):
        model = self.model([
            self.action("a1", ["a2"]), self.action("a2", ["a_done"]),
            self.action("b1", ["b2"]), self.action("b2", ["b_done"]),
            self.action("shared", ["a_shared", "b_shared"]),
            self.action("a_shared", ["a_done"]), self.action("b_shared", ["b_done"]),
            self.state("a_done", ["decrypt"], join_mode="any"),
            self.state("b_done", ["decrypt"], join_mode="any"),
            self.action("decrypt", ["flag"]), self.flag(),
        ])
        result = MilestoneMatcher(model).match([])
        self.assertEqual(result["next_milestone"]["id"], "shared")
        self.assertEqual(set(result["completion_plan"]["remaining_actions"]),
                         {"shared", "a_shared", "b_shared", "decrypt"})
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 4)

    def test_fork_hint_guides_the_selected_action(self):
        model = self.alternative_graph()
        model["milestones"].insert(0, self.state("start", ["long1", "short"]))
        result = RuleBasedSystem(progress_model=model).run(student_logs=[event("start observed")])
        self.assertEqual(result["hint_result"]["target_milestone"], "short")
        self.assertEqual(result["hint_result"]["hint_milestone"], "short")
        self.assertEqual(set(result["hint_result"]["hints"].values()), {"Do short"})

    def test_irrelevant_dead_end_does_not_replace_a_route_to_success(self):
        model = self.alternative_graph()
        model["milestones"].insert(0, self.action("dead", []))
        self.assertEqual(MilestoneMatcher(model).match([])["next_milestone"]["id"], "short")

    def test_output_only_legacy_steps_have_nonzero_cost(self):
        model = self.model([
            self.state("long1", ["long2"]), self.state("long2", ["flag"]),
            self.state("short", ["flag"]), self.flag("any"),
        ])
        result = MilestoneMatcher(model).match([])
        self.assertEqual(result["next_milestone"]["id"], "short")
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 2)

    def test_many_required_roots_produce_one_completion(self):
        model = self.model([self.action(f"a{index}", ["flag"]) for index in range(24)] + [self.flag()])
        result = MilestoneMatcher(model).match([])
        self.assertEqual(result["completion_plan"]["remaining_action_count"], 24)

    def test_plan_is_deterministic_and_does_not_change_matched_progress(self):
        matcher = MilestoneMatcher(self.alternative_graph())
        first, second = matcher.match([]), matcher.match([])
        self.assertEqual(first["completion_plan"], second["completion_plan"])
        self.assertFalse(any(state["reached"] for state in first["milestones"]))

    def test_shortest_cost_matches_exhaustive_state_search_on_small_dags(self):
        import heapq
        import random

        randomizer = random.Random(2026)
        for case in range(40):
            count = 7
            successors = [[] for _ in range(count)]
            parents = [[] for _ in range(count)]
            modes = [randomizer.choice(("all", "any")) for _ in range(count)]
            for child in range(1, count):
                parents[child] = randomizer.sample(range(child), randomizer.randint(1, min(child, 3)))
                for parent in parents[child]:
                    successors[parent].append(child)

            def search(initial=0):
                queue, visited = [(0, initial)], set()
                while queue:
                    cost, mask = heapq.heappop(queue)
                    if mask in visited:
                        continue
                    visited.add(mask)
                    if mask & (1 << (count - 1)):
                        return cost
                    for index in range(count):
                        if mask & (1 << index):
                            continue
                        values = [bool(mask & (1 << parent)) for parent in parents[index]]
                        if not values or (all(values) if modes[index] == "all" else any(values)):
                            heapq.heappush(queue, (cost + (index != count-1), mask | (1 << index)))
                self.fail("Constructed DAG has no completion")

            nodes = [self.action(f"a{index}", [f"a{child}" if child < count-1 else "flag" for child in successors[index]],
                                 join_mode=modes[index]) for index in range(count-1)]
            nodes.append(self.flag(modes[-1]))
            result = MilestoneMatcher(self.model(nodes)).match([])
            expected = search()
            self.assertEqual(result["completion_plan"]["remaining_action_count"], expected, case)
            chosen = int(result["next_milestone"]["id"][1:])
            self.assertEqual(1 + search(1 << chosen), expected, case)
