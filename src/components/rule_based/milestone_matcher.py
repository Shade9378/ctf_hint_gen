import re
from typing import Any

from src.common.milestones import learner_events, normalize_model


class MilestoneMatcher:
    def __init__(self, progress_model: dict[str, Any]):
        self.progress_model = normalize_model(progress_model)
        self.milestones = self.progress_model["milestones"]
        self.success_evidence = self.progress_model["success_evidence"]

    def match(self, student_logs: list[dict[str, Any]]) -> dict[str, Any]:
        states = {n["id"]: {
            "id": n["id"], "milestone": n["milestone"], "reached": False,
            "attempted": False, "confirmed": False, "status": "unreached",
            "input_evidence": n.get("input_evidence"),
            "output_evidence": n.get("output_evidence"),
            "matched_source": None, "matched_text": None,
            "entry_index": None, "cmd": None,
        } for n in self.milestones}

        def eligible(node):
            values = [states[p]["reached"] for p in node["prerequisites"]]
            return not values or (any(values) if node["prerequisite_mode"] == "any" else all(values))

        success_match = None
        for index, entry in enumerate(student_logs):
            if not learner_events([entry]):
                continue
            output = "\n".join(str(entry.get(k) or "") for k in ("output", "stdout", "stderr"))
            cmd = str(entry.get("cmd") or "")
            successful = entry.get("exit_code") in {None, 0}
            # repeat here let one command confirm adjacent observable states
            for _ in range(len(self.milestones)):
                changed = False
                for node in self.milestones:
                    state = states[node["id"]]
                    if state["reached"] or not eligible(node):
                        continue
                    input_match = self._search(node.get("input_evidence"), cmd)
                    output_match = self._search(node.get("output_evidence"), output) if successful else None
                    if input_match:
                        state["attempted"] = True
                        state["status"] = "attempted"
                    match = output_match or (input_match if successful and not node.get("output_evidence") else None)
                    if match is None:
                        continue
                    state.update(
                        reached=True, confirmed=output_match is not None,
                        status="confirmed" if output_match else "attempted",
                        matched_source="output" if output_match else "input",
                        matched_text=match.group(0), entry_index=index, cmd=cmd,
                    )
                    changed = True
                if not changed:
                    break
            flag_match = self._search(self.success_evidence, output) if successful else None
            terminals = [n for n in self.milestones if n["is_success"]]
            if flag_match and any(states[n["id"]]["confirmed"] for n in terminals):
                success_match = {"entry_index": index, "cmd": cmd, "matched_text": flag_match.group(0)}

        solved = success_match is not None
        ready = [n for n in self.milestones if not states[n["id"]]["reached"] and eligible(n)]
        pending = [n for n in self.milestones if states[n["id"]]["reached"] and
                   not states[n["id"]]["confirmed"] and n["successors"] and
                   not any(states[s]["reached"] for s in n["successors"])]
        # newest reached predecessor give the active branch first choice
        def priority(node):
            indexes = [states[p]["entry_index"] for p in node["prerequisites"] if states[p]["reached"]]
            return max(indexes, default=-1)

        target = None if solved else (max(pending, key=lambda n: states[n["id"]]["entry_index"]) if pending else
                                      max(ready, key=priority) if ready else None)
        return {
            "solved": solved, "success_match": success_match,
            "milestones": list(states.values()), "next_milestone": target,
            "ready_milestones": [n["id"] for n in ready],
            "hint_mode": "verify_action" if target in pending else "next_step",
        }

    @staticmethod
    def _search(pattern, text):
        return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) if pattern else None
