import json
import re
from src.common.milestones import HINT_LEVELS

HINT_SCHEMA = dict(type="object", properties={k: dict(type="string", minLength=1, maxLength=240) for k in HINT_LEVELS},
                   required=list(HINT_LEVELS), additionalProperties=False)
NODE_SCHEMA = dict(type="object", properties=dict(
    id=dict(type="string"), goal=dict(type="string"),
    output_evidence=dict(type="string", minLength=1, maxLength=4096),
    input_evidence=dict(type="string", minLength=1, maxLength=4096),
    successors=dict(type="array", items=dict(type="string")),
    join_mode=dict(type="string", enum=["all", "any"], default="all"),
    hints=HINT_SCHEMA,
    verification_hints=HINT_SCHEMA,
), required=["id", "goal", "successors", "hints"],
                  anyOf=[dict(required=["input_evidence", "verification_hints"]), dict(required=["output_evidence"])],
                  additionalProperties=False)
GRAPH_SCHEMA = dict(type="object", properties=dict(
    challenge_id=dict(type="string"), challenge_name=dict(type="string"),
    success_evidence=dict(type="string"),
    milestones=dict(type="array", items=NODE_SCHEMA, minItems=1),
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
        for value in schema.values():
            _bound(value)
    elif isinstance(schema, list):
        for value in schema:
            _bound(value)

for _schema in (GRAPH_SCHEMA, DIRECT_SCHEMA):
    _bound(_schema)


def escape_generated_evidence(graph, *, existing_model=None):
    import copy
    graph = copy.deepcopy(graph)
    previous = {node["id"]: node for node in (existing_model or {}).get("milestones", [])}
    for node in graph["milestones"]:
        for field in ("input_evidence", "output_evidence"):
            evidence = node.get(field)
            if not evidence or (field == "output_evidence" and evidence == graph["success_evidence"]):
                continue
            if node["id"] in previous and evidence == previous[node["id"]].get(field):
                continue
            node[field] = re.escape(evidence)
    return graph
