import copy
import re
from typing import Any


DEFAULT_FLAG_PATTERN = r"(?:picoCTF|academy)\{[^}\r\n]+\}"


HINT_LEVELS = (
    "level_1_conceptual", "level_2_observation",
    "level_3_method_tool", "level_4_bottom_out",
)


def validate_hints(hints):
    if not isinstance(hints, dict) or any(
        not isinstance(hints.get(key), str) or not hints[key].strip() for key in HINT_LEVELS
    ):
        raise ValueError("Hints must contain four non-empty hint levels.")


def incoming_edges(nodes):
    incoming = {node["id"]: [] for node in nodes}
    for node in nodes:
        for child in node["successors"]:
            if child not in incoming:
                raise ValueError(f"Unknown successor {child} in {node['id']}.")
            incoming[child].append(node["id"])
    return incoming


def normalize_model(model: dict[str, Any], *, require_graph=False) -> dict[str, Any]:
    """this validate a DAG and migrate legacy ordered milestone lists"""
    if not isinstance(model, dict):
        raise ValueError("A milestone model must be an object.")
    result = copy.deepcopy(model)
    if not isinstance(result.get("challenge_id"), str) or not result["challenge_id"]:
        raise ValueError("A milestone model needs a challenge_id.")
    nodes = result.get("milestones")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("A milestone model needs a non-empty milestones list.")
    if any(not isinstance(node, dict) for node in nodes):
        raise ValueError("Every milestone must be an object.")
    legacy = not any("prerequisites" in n or "successors" in n for n in nodes)
    parents_only = not legacy and not any("successors" in n for n in nodes)
    if legacy and require_graph:
        raise ValueError("Generated models must include explicit graph edges.")
    ids = []
    for node in nodes:
        node_id = node.get("id") or node.get("milestone")
        if not isinstance(node_id, str) or not node_id or node_id in ids:
            raise ValueError("Milestone ids must be unique non-empty strings.")
        ids.append(node_id)
        node["id"] = node_id
        node.setdefault("milestone", node_id)
        if not isinstance(node.get("goal"), str) or not node["goal"]:
            raise ValueError(f"Milestone {node_id} needs a goal.")
        if "evidence" in node and "output_evidence" not in node:
            node["output_evidence"] = node["evidence"]
        if not (node.get("input_evidence") or node.get("output_evidence")):
            raise ValueError(f"Milestone {node_id} needs input or output evidence.")
        for key in ("input_evidence", "output_evidence"):
            if node.get(key):
                if not isinstance(node[key], str):
                    raise ValueError(f"{node_id}.{key} must be a regex string.")
                try:
                    re.compile(node[key])
                except re.error as exc:
                    raise ValueError(f"Invalid evidence regex in {node_id}: {exc}") from exc
        if legacy or parents_only:
            node["successors"] = []
        elif "successors" not in node:
            raise ValueError("Graph nodes need explicit successors.")
        for key in ("successors", "prerequisites"):
            if key not in node:
                continue
            if not isinstance(node[key], list) or any(not isinstance(x, str) for x in node[key]):
                raise ValueError(f"{node_id}.{key} must be a list of ids.")
            if len(set(node[key])) != len(node[key]):
                raise ValueError(f"Duplicate edges in {node_id}.{key}.")
        old_mode = node.pop("prerequisite_mode", None)
        if old_mode is not None and "join_mode" in node and old_mode != node["join_mode"]:
            raise ValueError("Conflicting legacy and current join modes.")
        node.setdefault("join_mode", old_mode if old_mode is not None else "all")
        if node["join_mode"] not in ("all", "any"):
            raise ValueError("join_mode must be all or any.")
        if "hints" not in node:
            if not legacy:
                raise ValueError(f"Graph milestone {node_id} needs four associated hints.")
            node["hints"] = dict(zip(HINT_LEVELS, (
                node.get("concept", node["goal"]), node.get("observation", node["goal"]),
                node.get("tool_used", node["goal"]), node.get("next_cmd", node["goal"]),
            )))
        validate_hints(node["hints"])
        if require_graph and node.get("input_evidence") and not node.get("output_evidence") and "verification_hints" not in node:
            raise ValueError(f"Input-only milestone {node_id} needs four verification hints.")
        if "verification_hints" in node:
            validate_hints(node["verification_hints"])
    if legacy:
        for left, right in zip(nodes, nodes[1:]):
            left["successors"] = [right["id"]]
    by_id = {n["id"]: n for n in nodes}
    if parents_only:
        for node in nodes:
            if "prerequisites" not in node:
                raise ValueError("Legacy parent-only graphs need a parent list on every node.")
            for parent in node["prerequisites"]:
                if parent not in by_id:
                    raise ValueError(f"Unknown legacy parent {parent}.")
                by_id[parent]["successors"].append(node["id"])
    incoming = incoming_edges(nodes)
    for node in nodes:
        if "prerequisites" in node and set(node["prerequisites"]) != set(incoming[node["id"]]):
            raise ValueError(f"Inconsistent legacy prerequisite edges for {node['id']}.")
        node.pop("prerequisites", None)
    visiting, visited = set(), set()

    def visit(node_id):
        if node_id in visiting:
            raise ValueError("Milestone graph must be acyclic.")
        if node_id in visited:
            return
        visiting.add(node_id)
        for child in by_id[node_id]["successors"]:
            visit(child)
        visiting.remove(node_id)
        visited.add(node_id)

    for node_id in by_id:
        visit(node_id)
    for node in nodes:
        node.setdefault("is_success", not node["successors"])
        if not isinstance(node["is_success"], bool) or (node["is_success"] and not node.get("output_evidence")):
            raise ValueError("Success nodes need output evidence and a boolean is_success.")
    if not any(n["is_success"] for n in nodes):
        raise ValueError("A milestone graph needs a success node.")
    success = result.get("success_evidence")
    if not isinstance(success, str) or not success:
        raise ValueError("A milestone model needs success_evidence.")
    try:
        re.compile(success)
    except re.error as exc:
        raise ValueError(f"Invalid success_evidence: {exc}") from exc
    result["schema_version"] = 3
    return result


def learner_events(logs):
    return [entry for entry in logs if isinstance(entry, dict) and
            entry.get("action_type") in {None, "shell_command", "student_command", "run_command", "llm_command"}]
