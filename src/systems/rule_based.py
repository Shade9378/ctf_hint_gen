from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from src.components.rule_based.hint_gen import HintGenerator
from src.components.rule_based.milestone_matcher import MilestoneMatcher

class RuleBasedSystem:
    def __init__(self, progress_model_path: str | Path | None = None, *, progress_model=None):
        self.progress_model_path = Path(progress_model_path) if progress_model_path else None
        self.progress_model = progress_model if progress_model is not None else self._load_json(self.progress_model_path)

        self.matcher = MilestoneMatcher(self.progress_model)
        self.progress_model = self.matcher.progress_model
        self.hint_generator = HintGenerator()

    def run(
        self,
        *,
        student_logs: List[Dict[str, Any]],
        challenge_context: str = "",
    ) -> Dict[str, Any]:
        match_result = self.matcher.match(student_logs)

        if match_result["solved"]:
            status = "solved"
            target_milestone = None
            hints = self.hint_generator.generate(None)
        else:
            status = "hint_generated"
            target_milestone = match_result["next_milestone"]
            hints = self.hint_generator.generate(
                match_result["hint_milestone"], verify_action=match_result["hint_mode"] == "verify_action")

        return {
            "status": status,
            "source": "rule_based_milestone_graph",
            "challenge_id": self.progress_model.get("challenge_id"),
            "student_state": match_result,
            "solution": {
                "progress_model_path": str(self.progress_model_path),
                "policy": self.progress_model.get("policy", {}),
                "challenge_context": challenge_context,
            },
            "controller_result": None,
            "hint_result": {
                "status": "no_hint_needed" if target_milestone is None else "hints_generated",
                "target_milestone": None if target_milestone is None else target_milestone["id"],
                "hint_milestone": None if match_result["hint_milestone"] is None else match_result["hint_milestone"]["id"],
                "hints": hints,
            },
        }

    def _load_json(self, path: Path) -> Dict[str, Any]:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
