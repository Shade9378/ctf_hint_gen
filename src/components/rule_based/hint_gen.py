from __future__ import annotations

from typing import Any, Dict, Optional

from src.common.milestones import HINT_LEVELS


class HintGenerator:
    def generate(self, milestone: Optional[Dict[str, Any]], *, verify_action=False) -> Dict[str, str]:
        """
        Expected shape:
        {
          "level_1_conceptual": "...",
          "level_2_observation": "...",
          "level_3_method_tool": "...",
          "level_4_bottom_out": "..."
        }
        """
        if milestone is None:
            return {level_key: "" for level_key in HINT_LEVELS}

        if verify_action:
            return milestone.get("verification_hints") or dict(zip(HINT_LEVELS, (
                "An attempted action still needs evidence that it succeeded.",
                "Check the result of your last action before proceeding.",
                "Inspect the resulting artifact or state to verify success.",
                "Verify the last action succeeded: " + milestone.get("observation", milestone["goal"]),
            )))

        return dict(milestone["hints"])
