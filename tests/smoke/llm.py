import json

from src.common.milestones import HINT_LEVELS
from src.systems.llm import LLMSystem
from tests.fake_model import FakeModelClient


def smoke_response():
    hints = dict.fromkeys(HINT_LEVELS, "Inspect the challenge artifact before proceeding.")
    return {"hints": hints}


if __name__ == "__main__":
    result = LLMSystem(model_client=FakeModelClient(smoke_response())).run(student_state=[], challenge_context="Inspect an artifact")
    assert result["status"] == "hint_generated", result
    print(json.dumps(result, indent=2))
    print("direct LLM smoke test passed")
