from pathlib import Path

from src.systems.rule_based import RuleBasedSystem


class HybridSystem(RuleBasedSystem):
    """this allocate stored LLM hints with deterministic evidence matcher"""

    def __init__(self, *, milestone_path: str | Path | None = None, milestone_model=None):
        super().__init__(progress_model_path=milestone_path, progress_model=milestone_model)
        if self.progress_model.get("provenance") != "execution_verified_llm":
            raise ValueError("Hybrid requires a model generated from verified solution traces.")
        if milestone_path and self.progress_model.get("hint_policy") != "input_verification_output_successors":
            raise ValueError("Regenerate this cached hybrid model to use input verification and successor hints.")

    def run(self, *, student_logs, challenge_context=""):
        result = super().run(student_logs=student_logs, challenge_context=challenge_context)
        result["source"] = "verified_milestone_graph_evidence_matcher"
        return result
