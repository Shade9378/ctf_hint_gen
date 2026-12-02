import json
from src.common.milestones import HINT_LEVELS

HINT_SCHEMA = dict(type="object", properties={k: dict(type="string", minLength=1, maxLength=240) for k in HINT_LEVELS},
                   required=list(HINT_LEVELS), additionalProperties=False)
NODE_SCHEMA = dict(type="object", properties=dict(
    id=dict(type="string"), goal=dict(type="string"),
    output_evidence=dict(type="string"), input_evidence=dict(type="string"),
    prerequisites=dict(type="array", items=dict(type="string")),
    successors=dict(type="array", items=dict(type="string")),
    prerequisite_mode=dict(type="string", enum=["all", "any"]),
    hints=HINT_SCHEMA,
), required=["id", "goal", "output_evidence", "prerequisites", "successors", "prerequisite_mode", "hints"],
                  additionalProperties=False)
GRAPH_SCHEMA = dict(type="object", properties=dict(
    challenge_id=dict(type="string"), challenge_name=dict(type="string"),
    success_evidence=dict(type="string"),
    milestones=dict(type="array", items=NODE_SCHEMA, minItems=3, maxItems=4),
), required=["challenge_id", "challenge_name", "success_evidence", "milestones"], additionalProperties=False)
DIRECT_SCHEMA = dict(type="object", properties=dict(
    milestone_model=GRAPH_SCHEMA,
    student_state=dict(type="object", properties=dict(
        solved=dict(type="boolean"),
        milestones=dict(type="array", items=dict(type="object", properties=dict(
            id=dict(type="string"), status=dict(type="string", enum=["unreached", "attempted", "confirmed"])),
            required=["id", "status"], additionalProperties=False)),
        next_milestone=dict(type=["string", "null"])),
        required=["solved", "milestones", "next_milestone"], additionalProperties=False),
    hint_result=dict(type="object", properties=dict(
        target_milestone=dict(type=["string", "null"]), hints=HINT_SCHEMA),
        required=["target_milestone", "hints"], additionalProperties=False),
), required=["milestone_model", "student_state", "hint_result"], additionalProperties=False)
ACTION_SCHEMA = dict(type="object", properties=dict(
    action=dict(type="string", enum=["run_command", "submit_flag", "retrieve", "stop"]),
    cmd=dict(type="string"), flag=dict(type="string"), query=dict(type="string"),
    summary=dict(type="string"), reason=dict(type="string")),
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
    template = graph["properties"]["milestones"]["items"]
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
