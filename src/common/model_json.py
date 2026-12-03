import json
import re
from src.common.milestones import DEFAULT_FLAG_PATTERN, HINT_LEVELS

HINT_SCHEMA = dict(type="object", properties={k: dict(type="string", minLength=1, maxLength=240) for k in HINT_LEVELS},
                   required=list(HINT_LEVELS), additionalProperties=False)
NODE_SCHEMA = dict(type="object", properties=dict(
    id=dict(type="string"), goal=dict(type="string"),
    output_evidence=dict(type="string"), input_evidence=dict(type="string"),
    prerequisites=dict(type="array", items=dict(type="string")),
    successors=dict(type="array", items=dict(type="string")),
    prerequisite_mode=dict(type="string", enum=["all", "any"]),
    hints=HINT_SCHEMA,
    verification_hints=HINT_SCHEMA,
), required=["id", "goal", "output_evidence", "prerequisites", "successors", "prerequisite_mode", "hints"],
                  additionalProperties=False)
GRAPH_SCHEMA = dict(type="object", properties=dict(
    challenge_id=dict(type="string"), challenge_name=dict(type="string"),
    success_evidence=dict(type="string"),
    milestones=dict(type="array", items=NODE_SCHEMA, minItems=1, maxItems=8),
), required=["challenge_id", "challenge_name", "success_evidence", "milestones"], additionalProperties=False)
DIRECT_HINT_SCHEMA = dict(type="object", properties={
    key: dict(type="string", minLength=1, maxLength=480) for key in HINT_LEVELS},
    required=list(HINT_LEVELS), additionalProperties=False)
DIRECT_SCHEMA = dict(type="object", properties=dict(hints=DIRECT_HINT_SCHEMA),
                     required=["hints"], additionalProperties=False)
ACTION_SCHEMA = dict(type="object", properties=dict(
    action=dict(type="string", enum=["run_command", "submit_flag", "retrieve"]),
    cmd=dict(type="string"), flag=dict(type="string"), query=dict(type="string"),
    summary=dict(type="string")),
    required=["action"], additionalProperties=False)


def response_text(model, prompt, schema):
    if hasattr(model, "generate_structured"):
        return json.dumps(model.generate_structured(prompt, schema))
    return model.generate(prompt)



def _bound(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "string":
            schema.setdefault("maxLength", 180)
        if schema.get("type") == "array":
            schema.setdefault("maxItems", 8)
        for value in schema.values():
            _bound(value)
    elif isinstance(schema, list):
        for value in schema:
            _bound(value)

for _schema in (GRAPH_SCHEMA, DIRECT_SCHEMA):
    _bound(_schema)


def linear_demo_graph(graph_schema, evidence_groups=None):
    import copy
    graph = copy.deepcopy(graph_schema)
    milestones = graph["properties"]["milestones"]
    template = milestones["items"] if isinstance(milestones.get("items"), dict) else milestones["prefixItems"][0]
    nodes = []
    for index in range(3):
        node = copy.deepcopy(template)
        props = node["properties"]
        props.pop("input_evidence", None)
        props["id"] = {"const": f"m{index+1}"}
        props["prerequisites"] = {"const": [] if index == 0 else [f"m{index}"]}
        props["successors"] = {"const": [] if index == 2 else [f"m{index+2}"]}
        props["prerequisite_mode"] = {"const": "all"}
        if evidence_groups:
            props["output_evidence"] = {"type": "string", "enum": evidence_groups[index]}
        nodes.append(node)
    graph["properties"]["milestones"] = {"type": "array", "prefixItems": nodes, "items": False,
                                            "minItems": 3, "maxItems": 3}
    return graph


def numbered_graph(graph_schema, *, topological=False):
    import copy
    graph = copy.deepcopy(graph_schema)
    graph["properties"]["success_evidence"] = {"const": DEFAULT_FLAG_PATTERN}
    array = graph["properties"]["milestones"]
    maximum = array["maxItems"]
    ids = [f"m{index+1}" for index in range(maximum)]
    nodes = []
    for index, mid in enumerate(ids):
        node = copy.deepcopy(array["items"])
        node["properties"]["id"] = {"const": mid}
        node["properties"].pop("successors")
        node["required"].remove("successors")
        parents = ids[:index] if topological else [value for value in ids if value != mid]
        if parents:
            node["properties"]["prerequisites"]["items"] = {"enum": parents}
        else:
            node["properties"]["prerequisites"] = {"const": []}
        nodes.append(node)
    graph["properties"]["milestones"] = {"type": "array", "prefixItems": nodes,
        "items": False, "minItems": array["minItems"], "maxItems": maximum}
    return graph


def complete_graph(graph, *, existing_model=None):
    import copy
    graph = copy.deepcopy(graph)
    previous = {node["id"]: node for node in (existing_model or {}).get("milestones", [])}
    by_id = {node["id"]: node for node in graph["milestones"]}
    for node in by_id.values():
        for field in ("input_evidence", "output_evidence"):
            evidence = node.get(field)
            if not evidence or (field == "output_evidence" and evidence == graph["success_evidence"]):
                continue
            if node["id"] in previous and evidence == previous[node["id"]].get(field):
                continue
            node[field] = re.escape(evidence)
        node["successors"] = []
    for node in by_id.values():
        for parent in node["prerequisites"]:
            if parent not in by_id:
                raise ValueError("Unknown prerequisite: " + parent)
            by_id[parent]["successors"].append(node["id"])
    return graph
