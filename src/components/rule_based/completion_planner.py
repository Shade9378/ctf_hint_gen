from functools import lru_cache


class CompletionPlanner:
    def __init__(self, nodes, incoming):
        self.nodes = nodes
        self.by_id = {node["id"]: node for node in nodes}
        self.incoming = incoming
        self.bits = {node["id"]: 1 << index for index, node in enumerate(nodes)}
        self.action_mask = 0
        for node in nodes:
            parents = incoming[node["id"]]
            paired_output = parents and any(self.by_id[parent].get("input_evidence") for parent in parents)
            if node.get("input_evidence") or not paired_output:
                self.action_mask |= self.bits[node["id"]]

    @staticmethod
    def minimal_sets(plans):
        result = []
        size = -1
        smaller_count = 0
        for plan in sorted(set(plans), key=lambda item: (item.bit_count(), item)):
            if plan.bit_count() != size:
                size = plan.bit_count()
                smaller_count = len(result)
            if not any(result[index] & plan == result[index] for index in range(smaller_count)):
                result.append(plan)
        return tuple(result)

    def select(self, states, ready, pending):
        @lru_cache(maxsize=None)
        def required(mid):
            if states[mid]["reached"]:
                return (0,)
            parents = self.incoming[mid]
            if not parents:
                plans = (0,)
            elif self.by_id[mid]["join_mode"] == "any":
                plans = self.minimal_sets(plan for parent in parents for plan in required(parent))
            else:
                plans = (0,)
                for parent in parents:
                    # union keeps shared work counted once across required branches
                    plans = self.minimal_sets(left | right for left in plans for right in required(parent))
            return self.minimal_sets(plan | self.bits[mid] for plan in plans)

        plans = self.minimal_sets(plan for node in self.nodes if node["is_success"] for plan in required(node["id"]))

        def cost(plan):
            return (plan & self.action_mask).bit_count()

        def current_priority(node):
            return max((states[parent]["entry_index"] for parent in self.incoming[node["id"]]
                        if states[parent]["reached"]), default=-1)

        if pending:
            target = max(pending, key=lambda node: states[node["id"]]["entry_index"])
            choices = [plan for plan in plans if any(plan & self.bits[child] for child in target["successors"])]
            selected = min(choices or plans, key=lambda plan: (cost(plan), plan.bit_count(), plan)) if plans else 0
            reason = "verify_action"
        else:
            candidates = [node for node in ready if any(plan & self.bits[node["id"]] for plan in plans)]
            if not candidates:
                return None, None
            latest = max(map(current_priority, candidates))
            if latest >= 0:
                candidates = [node for node in candidates if current_priority(node) == latest]
                reason = "continue_current_route"
            else:
                reason = "shortest_valid_completion"
            options = [(cost(plan), plan.bit_count(), index, plan, node)
                       for index, node in enumerate(candidates) for plan in plans if plan & self.bits[node["id"]]]
            _, _, _, selected, target = min(options, key=lambda option: option[:4])

        ordered = []
        completed = {mid for mid, state in states.items() if state["reached"]}
        remaining = {node["id"] for node in self.nodes if selected & self.bits[node["id"]]}
        while remaining:
            eligible = [node for node in self.nodes if node["id"] in remaining and (
                not self.incoming[node["id"]] or
                (any(parent in completed for parent in self.incoming[node["id"]]) if node["join_mode"] == "any"
                 else all(parent in completed for parent in self.incoming[node["id"]])))]
            if not eligible:
                raise ValueError("Completion plan contains unsatisfied dependencies.")
            next_node = next((node for node in eligible if node["id"] == target["id"]), eligible[0])
            ordered.append(next_node["id"])
            remaining.remove(next_node["id"])
            completed.add(next_node["id"])
        return target, {"selection_reason": reason, "next_milestone": target["id"],
                        "milestones": ordered, "remaining_action_count": cost(selected),
                        "remaining_actions": [mid for mid in ordered if self.bits[mid] & self.action_mask]}
